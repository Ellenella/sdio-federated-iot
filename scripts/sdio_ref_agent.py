#!/usr/bin/env python3
"""Reference agent + preflight probe for the SDIO management plane.

UBUNTU-OWNED TEST TOOL. It is NOT Windows B's agent.py and does not replace
it. It exists to (1) exercise the coordinator in host-mode tests and (2) let
the Windows A/B owners run a management preflight before their own agent is
wired. It moves no MQTT data. Results are not R01-R10 evidence.

Only dependency: autobahn (pip install autobahn). TLS is always verified
against the lab CA (``--ca``) with hostname checking; there is no flag to
disable verification.

Modes
  probe  join, run allowed calls and the denied-call matrix, print JSON, exit
  agent  register, then poll serially; ACK installs (echo offer_seq) after
         every renewal; ACK removals; enforce local deadlines; serve read_local

    SDIO_TICKET=... python sdio_ref_agent.py probe --url wss://sdio-mgmt.lab:8443/ws \\
        --ca ca.crt --domain intersection-b
    SDIO_TICKET=... python sdio_ref_agent.py agent --url ... --ca ca.crt \\
        --domain intersection-b --export sensor-1 --duration 60
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import ssl
import sys
import time
from typing import Any, Optional

REALM = "sdio"
P = "sdio.coordinator.v1."
OTHER = {"intersection-a": "intersection-b", "intersection-b": "intersection-a"}


def emit(**kw: Any) -> None:
    kw.setdefault("t", round(time.time(), 3))
    print(json.dumps(kw, sort_keys=True), flush=True)


def tls_context(ca: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=ca)  # CERT_REQUIRED, check_hostname=True
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def ticket_from_env(path: Optional[str]) -> str:
    if path:
        if os.name == "posix" and os.stat(path).st_mode & 0o077:
            sys.exit(f"{path} must not be group/world readable")
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    t = os.environ.get("SDIO_TICKET")
    if not t:
        sys.exit("set SDIO_TICKET or pass --ticket-file")
    return t


def err_uri(exc: BaseException) -> str:
    return getattr(exc, "error", None) or type(exc).__name__


async def connect(url: str, ca: Optional[str], authid: str, ticket: str, timeout: float = 10.0,
                  connect_host: Optional[str] = None):
    """Join and return (session, details). Raises on failure."""
    from autobahn.asyncio.wamp import ApplicationSession
    from autobahn.asyncio.websocket import WampWebSocketClientFactory
    from autobahn.wamp import auth as _auth  # noqa: F401  (ensures ticket support present)
    from autobahn.wamp.types import ComponentConfig
    from urllib.parse import urlparse

    joined: asyncio.Future = asyncio.get_running_loop().create_future()

    class S(ApplicationSession):
        def onConnect(self):
            self.join(REALM, authmethods=["ticket"], authid=authid)

        def onChallenge(self, challenge):
            if challenge.method != "ticket":
                raise Exception(f"unexpected auth method {challenge.method}")
            return ticket

        async def onJoin(self, details):
            if not joined.done():
                joined.set_result((self, details))

        def onLeave(self, details):
            if not joined.done():
                joined.set_exception(ConnectionRefusedError(f"left: {details.reason} {details.message}"))
            super().onLeave(details)

        def onDisconnect(self):
            if not joined.done():
                joined.set_exception(ConnectionError("disconnected before join"))

    u = urlparse(url)
    if u.scheme == "unix":
        factory = WampWebSocketClientFactory(lambda: S(ComponentConfig(REALM)), url="ws://localhost/ws")
        coro = asyncio.get_running_loop().create_unix_connection(factory, u.path)
    else:
        if u.scheme == "wss":
            if not ca:
                sys.exit("--ca is required for wss")
            ssl_ctx: Any = tls_context(ca)
        elif u.scheme == "ws":
            ssl_ctx = None  # only used by tests to prove plain ws is refused
        else:
            sys.exit("url must be wss://")
        factory = WampWebSocketClientFactory(lambda: S(ComponentConfig(REALM)), url=url)
        coro = asyncio.get_running_loop().create_connection(
            factory, connect_host or u.hostname, u.port or (443 if ssl_ctx else 80), ssl=ssl_ctx,
            server_hostname=u.hostname if ssl_ctx else None)
    transport, _proto = await asyncio.wait_for(coro, timeout)
    try:
        return await asyncio.wait_for(joined, timeout)
    except BaseException:
        transport.close()
        raise


# ------------------------------------------------------------------- probe
async def probe(a: argparse.Namespace) -> int:
    from autobahn.wamp.types import RegisterOptions

    res: dict[str, Any] = {"domain": a.domain, "url": a.url, "checks": []}

    def check(name: str, expect: str, ok: bool, detail: str = "") -> None:
        res["checks"].append({"name": name, "expect": expect, "pass": ok, "detail": detail})

    try:
        session, details = await connect(a.url, a.ca, a.domain, ticket_from_env(a.ticket_file),
                                         connect_host=a.connect_host)
    except BaseException as exc:  # noqa: BLE001
        check("join", "allowed", False, f"{type(exc).__name__}: {exc}")
        emit(result="probe", **res)
        return 1
    check("join", "allowed", True, f"authrole={details.authrole} session={details.session}")
    check("authrole", f"agent-{a.domain}", details.authrole == f"agent-{a.domain}", details.authrole)

    async def expect_ok(name: str, coro) -> Any:
        try:
            out = await coro
            check(name, "allowed", True)
            return out
        except BaseException as exc:  # noqa: BLE001
            check(name, "allowed", False, err_uri(exc))

    async def expect_denied(name: str, coro, uris=("wamp.error.not_authorized",)) -> None:
        try:
            out = await coro
            check(name, "denied", False, f"unexpectedly succeeded: {str(out)[:120]}")
            if hasattr(out, "unregister"):
                await out.unregister()
        except BaseException as exc:  # noqa: BLE001
            check(name, "denied", err_uri(exc) in uris, err_uri(exc))

    opts = RegisterOptions(match="exact")
    own = f"sdio.agent.v1.{a.domain}.read_local"
    reg = await expect_ok("register own read_local", session.register(lambda *x, **k: None, own, options=opts))
    if reg is not None:
        await reg.unregister()
    await expect_ok("call register", session.call(P + "register", {"inventory": []}))
    out = await expect_ok("call poll_assignments", session.call(P + "poll_assignments", {}))
    if out is not None:
        check("poll outcome ok", "ok", out.get("outcome") == "ok", str(out.get("outcome")))
    await expect_ok("call discover", session.call(P + "discover", {}))

    other = OTHER.get(a.domain, "intersection-x")
    await expect_denied(f"register {other}.read_local",
                        session.register(lambda *x, **k: None, f"sdio.agent.v1.{other}.read_local", options=opts))
    await expect_denied(f"register {other}.controller_sync",
                        session.register(lambda *x, **k: None, f"sdio.agent.v1.{other}.controller_sync", options=opts))
    # Crossbar reports procedure_already_exists before authorization for a URI the
    # coordinator holds; either way the registration is refused. The unused URI
    # below proves the authorization denial itself.
    await expect_denied("register held coordinator URI",
                        session.register(lambda *x, **k: None, P + "register", options=opts),
                        uris=("wamp.error.not_authorized", "wamp.error.procedure_already_exists"))
    await expect_denied("register unused coordinator-namespace URI",
                        session.register(lambda *x, **k: None, P + "probe_unused", options=opts))
    await expect_denied("call sync_intents", session.call(P + "sync_intents", {}))
    await expect_denied("call flow_status", session.call(P + "flow_status", {"flow_uid": "x"}))
    await expect_denied(f"call {other}.read_local", session.call(f"sdio.agent.v1.{other}.read_local", {}))
    await expect_denied("call unrelated URI", session.call("com.example.unrelated", {}))
    await expect_denied("subscribe", session.subscribe(lambda *x: None, "sdio.events"))
    await expect_denied("publish", session.publish("sdio.events", 1,
                                                   options=__import__("autobahn.wamp.types", fromlist=["PublishOptions"]).PublishOptions(acknowledge=True)))
    # Payload domain claims are cross-checked against the router identity.
    await expect_denied("ack with spoofed domain",
                        session.call(P + "ack_route", {"domain_id": other, "flow_uid": "x", "route_revision": 1,
                                                       "role": "source", "kind": "install"}),
                        uris=("sdio.error.not_authorized",))
    session.leave()
    res["passed"] = all(c["pass"] for c in res["checks"])
    emit(result="probe", **res)
    return 0 if res["passed"] else 1


# ------------------------------------------------------------------- agent
async def agent(a: argparse.Namespace) -> int:
    from autobahn.wamp.types import RegisterOptions

    session, details = await connect(a.url, a.ca, a.domain, ticket_from_env(a.ticket_file),
                                         connect_host=a.connect_host)
    emit(event="joined", domain=a.domain, authrole=details.authrole, session=details.session)
    inventory = [{"resource_id": r, "kind": "sensor", "exportable": True} for r in a.export]
    inventory += [{"resource_id": r, "kind": "actuator-input", "exportable": False} for r in a.local]
    seq = 0

    def read_local(payload: Optional[dict] = None, **_kw: Any) -> dict:
        nonlocal seq
        payload = payload or {}
        seq += 1
        return {"correlation_id": payload.get("correlation_id"), "resource_id": payload.get("resource_id"),
                "domain_id": a.domain, "value": seq, "sequence": seq, "source": "sdio_ref_agent"}

    await session.register(read_local, f"sdio.agent.v1.{a.domain}.read_local", options=RegisterOptions(match="exact"))
    # The coordinator may join the router after us (e.g. right after a management-plane restart):
    # until it has registered, register fails with wamp.error.no_such_procedure. Not authoritative,
    # so retry instead of exiting; any held deadlines are unaffected.
    while True:
        try:
            await session.call(P + "register", {"inventory": inventory})
            break
        except BaseException as exc:  # noqa: BLE001
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            emit(event="register-retry", error=err_uri(exc))
            await asyncio.sleep(1.0)
    emit(event="registered", inventory=[i["resource_id"] for i in inventory])

    # (flow_uid, role) -> {"revision", "deadline"(local monotonic)}
    bindings: dict[tuple[str, str], dict[str, Any]] = {}
    end = time.monotonic() + a.duration if a.duration else None
    while end is None or time.monotonic() < end:
        poll_start = time.monotonic()
        try:
            reply = await asyncio.wait_for(session.call(P + "poll_assignments", {}), a.poll_timeout)
            outcome = reply.get("outcome")
        except BaseException as exc:  # noqa: BLE001 - non-authoritative: keep deadlines
            reply, outcome = {}, f"exception:{err_uri(exc)}"
        if outcome == "not_registered":
            await session.call(P + "register", {"inventory": inventory})
            emit(event="re-registered")
        elif outcome == "ok":
            # Removals first: uninstall retiring revisions before installing new ones.
            for rem in reply.get("removals", []):
                key = (rem["flow_uid"], rem["role"])
                if key in bindings and bindings[key]["revision"] == rem["route_revision"]:
                    bindings.pop(key)
                await session.call(P + "ack_route", {
                    "flow_uid": rem["flow_uid"], "route_revision": rem["route_revision"], "role": rem["role"],
                    "kind": "removal"})
                emit(event="removed", flow=rem["flow_uid"], role=rem["role"], revision=rem["route_revision"],
                     reason=rem.get("reason", ""))
            for asg in reply.get("assignments", []):
                key = (asg["flow_uid"], asg["role"])
                cur = bindings.get(key)
                if cur is None or cur["revision"] != asg["route_revision"]:
                    emit(event="install", flow=asg["flow_uid"], role=asg["role"], revision=asg["route_revision"],
                         target=asg["destination_target"], source=f'{asg["source_domain"]}/{asg["source_resource"]}')
                bindings[key] = {"revision": asg["route_revision"], "deadline": poll_start + asg["lease_seconds"]}
                await session.call(P + "ack_route", {
                    "flow_uid": asg["flow_uid"], "route_revision": asg["route_revision"], "role": asg["role"],
                    "kind": "install", "offer_seq": asg["offer_seq"]})
        else:
            emit(event="poll-not-authoritative", outcome=outcome)
        now = time.monotonic()
        for key in [k for k, v in bindings.items() if v["deadline"] <= now]:
            emit(event="expired-locally", flow=key[0], role=key[1], revision=bindings.pop(key)["revision"])
        emit(event="state", outcome=outcome, active=[
            {"flow": k[0], "role": k[1], "revision": v["revision"], "remaining_s": round(v["deadline"] - now, 2)}
            for k, v in sorted(bindings.items())])
        await asyncio.sleep(max(0.0, a.poll_interval - (time.monotonic() - poll_start)))
    session.leave()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["probe", "agent"])
    ap.add_argument("--url", required=True, help="wss://sdio-mgmt.lab:8443/ws")
    ap.add_argument("--ca", help="lab CA certificate (required for wss)")
    ap.add_argument("--domain", required=True, help="authid = domain id, e.g. intersection-b")
    ap.add_argument("--connect-host", help="dial this address instead of resolving the URL host; TLS is "
                    "still verified for the URL host name (avoids a hosts-file entry)")
    ap.add_argument("--ticket-file", help="file holding the ticket (else env SDIO_TICKET)")
    ap.add_argument("--export", nargs="*", default=[], help="exportable resource ids")
    ap.add_argument("--local", nargs="*", default=[], help="non-exportable resource ids")
    ap.add_argument("--poll-interval", type=float, default=2.0)
    ap.add_argument("--poll-timeout", type=float, default=3.0)
    ap.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    a = ap.parse_args(argv)
    return asyncio.run(probe(a) if a.mode == "probe" else agent(a))


if __name__ == "__main__":
    raise SystemExit(main())
