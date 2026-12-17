"""Gate 2 WAMP smoke test: join the project router over WSS and probe denials.

Run on each Windows PC with that domain's config (spec §13 Gate 2 step 2):

    python -m sdio_federated_iot.evaluation.wamp_smoke --config configs/domain-a.yaml

* TLS: CA from ``wamp.ca_ref`` (required here), hostname verification on.
  Never disables verification.
* Auth: ``--authmethod ticket`` (Ubuntu's current router) or ``wampcra``;
  authid = ``wamp.authid``; secret from ``wamp.secret_ref`` (file path env).
* Reports the router-assigned authid/authrole, then checks that this agent is
  REFUSED (``wamp.error.not_authorized``) for: calling ``sdio.controller.sync``,
  calling the other domain's coordinator procedures, and registering the
  other domain's ``read_local``.  ``--call URI`` optionally makes one allowed
  call with ``{}`` and prints only the result keys.

URIs follow spec §8 (``{d}`` = a|b).  If Ubuntu still runs provisional-ubuntu-v1
URIs, pass ``--deny-uri`` / ``--call`` explicitly.  Output: JSON lines, no
secrets.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import sys
from pathlib import Path

from ..common.config import DomainConfig, load_domain_config
from ..common.secrets import SecretError, resolve_path, resolve_text_secret

NOT_AUTHORIZED = "wamp.error.not_authorized"


def domain_letter(domain_id: str) -> str:
    return domain_id.rsplit("-", 1)[1]


def default_denials(config: DomainConfig) -> tuple[list[str], list[str]]:
    """(URIs this agent must not CALL, URIs it must not REGISTER)."""

    other = "b" if domain_letter(config.domain_id) == "a" else "a"
    calls = ["sdio.controller.sync"] + [
        f"sdio.domain.{other}.{p}" for p in ("register", "poll", "ack", "snapshot")
    ]
    registers = [f"sdio.agent.{other}.read_local", "sdio.controller.sync"]
    return calls, registers


def tls_context(ca_path: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(ca_path))
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def answer_challenge(method: str, secret: str, extra: dict) -> str:
    if method == "ticket":
        return secret
    if method == "wampcra":
        from autobahn.wamp import auth

        key = secret
        if "salt" in extra:
            key = auth.derive_key(secret, extra["salt"], extra.get("iterations", 1000),
                                  extra.get("keylen", 32)).decode()
        return auth.compute_wcs(key, extra["challenge"]).decode()
    raise ValueError(f"unsupported auth method {method!r}")


def run(config: DomainConfig, *, authmethod: str, calls_denied: list[str], registers_denied: list[str],
        allowed_call: str | None, timeout: float, emit) -> bool:
    from autobahn.asyncio.wamp import ApplicationRunner, ApplicationSession
    from autobahn.wamp.exception import ApplicationError

    if config.wamp.ca_ref is None:
        emit({"check": "wamp.ca_ref configured", "pass": False})
        return False
    secret = resolve_text_secret(config.wamp.secret_ref)
    ctx = tls_context(resolve_path(config.wamp.ca_ref))
    outcome = {"ok": True, "joined": False}

    def record(entry: dict) -> None:
        outcome["ok"] &= bool(entry.get("pass", True))
        emit(entry)

    class Smoke(ApplicationSession):
        def onConnect(self):
            self.join(self.config.realm, authmethods=[authmethod], authid=config.wamp.authid)

        def onChallenge(self, challenge):
            return answer_challenge(challenge.method, secret, challenge.extra or {})

        async def onJoin(self, details):
            outcome["joined"] = True
            record({"check": "joined", "pass": details.authid == config.wamp.authid,
                    "realm": details.realm, "authid": details.authid, "authrole": details.authrole,
                    "authmethod": details.authmethod})
            for uri in calls_denied:
                await self._expect_denied("call", uri, lambda u=uri: self.call(u, {}))
            for uri in registers_denied:
                await self._expect_denied("register", uri, lambda u=uri: self.register(lambda *a, **k: None, u))
            if allowed_call:
                try:
                    result = await asyncio.wait_for(self.call(allowed_call, {}), timeout)
                    keys = sorted(result) if isinstance(result, dict) else type(result).__name__
                    record({"check": f"call {allowed_call}", "pass": True, "result_keys": keys})
                except (ApplicationError, TimeoutError) as exc:
                    record({"check": f"call {allowed_call}", "pass": False,
                            "error": getattr(exc, "error", type(exc).__name__)})
            self.leave()

        async def _expect_denied(self, action, uri, attempt):
            try:
                await asyncio.wait_for(attempt(), timeout)
                record({"check": f"{action} {uri} refused", "pass": False, "error": None})
            except ApplicationError as exc:
                record({"check": f"{action} {uri} refused", "pass": exc.error == NOT_AUTHORIZED,
                        "error": exc.error})
            except TimeoutError:
                record({"check": f"{action} {uri} refused", "pass": False, "error": "timeout"})

        def onDisconnect(self):
            asyncio.get_event_loop().stop()

    runner = ApplicationRunner(config.wamp.url, config.wamp.realm, ssl=ctx)
    try:
        runner.run(Smoke, log_level="warn")
    except (OSError, ssl.SSLError) as exc:
        emit({"check": f"connect {config.wamp.url}", "pass": False, "reason": type(exc).__name__})
        return False
    if not outcome["joined"]:
        emit({"check": "joined", "pass": False, "reason": "not joined (auth refused or connection lost)"})
        return False
    return outcome["ok"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate 2 WAMP/WSS smoke test")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--authmethod", choices=["ticket", "wampcra"], default="ticket")
    parser.add_argument("--deny-uri", action="append", help="replace default denied CALL URIs")
    parser.add_argument("--call", help="one allowed procedure to call with {}")
    parser.add_argument("--timeout", type=float, default=3.0)
    args = parser.parse_args(argv)
    config = load_domain_config(args.config)
    calls, registers = default_denials(config)
    emit = lambda obj: print(json.dumps(obj), flush=True)  # noqa: E731
    try:
        ok = run(config, authmethod=args.authmethod, calls_denied=args.deny_uri or calls,
                 registers_denied=registers, allowed_call=args.call, timeout=args.timeout, emit=emit)
    except SecretError as exc:
        emit({"check": "credentials", "pass": False, "reason": str(exc)})
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
