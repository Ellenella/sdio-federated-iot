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
Contract: sdio-spec-v1 (implementation specification §8 + agreed amendments).

  probe  join, run allowed calls and the denied-call matrix, print JSON, exit.
         It REGISTERS (to get a session), which replaces a running agent's session
         of the same domain: run it before the agent.
  agent  register (spec resources), then poll serially every poll_interval_seconds;
         ACK install once per revision, renewals extend deadlines without ACK;
         removal = absence from a successful poll, then ACK remove; enforce local
         deadlines (poll start + lease); serve read_local {request_id, observation}

    SDIO_TICKET=... python sdio_ref_agent.py probe --url wss://sdio-mgmt.lab:8443/ws \\
        --ca ca.crt --domain intersection-b
    SDIO_TICKET=... python sdio_ref_agent.py agent --url ... --ca ca.crt \\
        --domain intersection-b --export sensor-b --duration 60
    SDIO_TICKET=... python sdio_ref_agent.py agent ... --domain intersection-a --local upstream-traffic
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import ssl
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

REALM = "sdio"
SEG = {"intersection-a": "a", "intersection-b": "b"}   # spec §8 URI segment
OTHER = {"intersection-a": "intersection-b", "intersection-b": "intersection-a"}
SCHEMA = "traffic.observation.v1"
CAPABILITY = "vehicle-count"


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
def domain_uri(domain: str, op: str) -> str:
    return f"sdio.domain.{SEG[domain]}.{op}"


def read_local_uri(domain: str) -> str:
    return f"sdio.agent.{SEG[domain]}.read_local"


def probe_inventory() -> dict:
    """A harmless registration (one NON-exported sensor) used only to obtain a session."""
    return {"agent_instance": str(uuid.uuid4()), "resources": [
        {"id": "probe-sensor", "kind": "sensor", "capability": CAPABILITY, "schema": SCHEMA, "export": False}]}


async def probe(a: argparse.Namespace) -> int:
    from autobahn.wamp.types import PublishOptions, RegisterOptions

    res: dict[str, Any] = {"domain": a.domain, "url": a.url, "contract": "sdio-spec-v1", "checks": []}

    def check(name: str, expect: str, ok: bool, detail: str = "") -> None:
        res["checks"].append({"name": name, "expect": expect, "pass": ok, "detail": detail})

    if a.domain not in SEG:
        sys.exit(f"--domain must be one of {sorted(SEG)}")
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
    other = OTHER[a.domain]
    reg = await expect_ok("register own read_local",
                          session.register(lambda *x, **k: None, read_local_uri(a.domain), options=opts))
    if reg is not None:
        await reg.unregister()
    # NOTE: registering replaces this domain's current session (a running agent of the
    # same domain gets stale_session and must re-register). Run the probe before the agent.
    r = await expect_ok("call register", session.call(domain_uri(a.domain, "register"), probe_inventory()))
    sid = (r or {}).get("session_id")
    check("register reply", "session_id + poll_interval_seconds",
          isinstance(r, dict) and set(r) == {"session_id", "poll_interval_seconds"}, str(r)[:120])
    out = await expect_ok("call poll", session.call(domain_uri(a.domain, "poll"),
                                                    {"session_id": sid, "sensor_health": [], "route_health": []}))
    check("poll reply", "session_id + assignments",
          isinstance(out, dict) and set(out) == {"session_id", "assignments"} and out.get("session_id") == sid,
          str(out)[:120])
    await expect_ok("call discover", session.call(domain_uri(a.domain, "discover"), {
        "session_id": sid, "source_domain": other, "capability": CAPABILITY, "schema": SCHEMA}))

    await expect_denied(f"register {other} read_local",
                        session.register(lambda *x, **k: None, read_local_uri(other), options=opts))
    # Crossbar reports procedure_already_exists before authorization for a URI the
    # coordinator holds; either way the registration is refused. The unused URI
    # below proves the authorization denial itself.
    await expect_denied("register held coordinator URI",
                        session.register(lambda *x, **k: None, domain_uri(a.domain, "register"), options=opts),
                        uris=("wamp.error.not_authorized", "wamp.error.procedure_already_exists"))
    await expect_denied("register unused domain-namespace URI",
                        session.register(lambda *x, **k: None, f"sdio.domain.{SEG[a.domain]}.probe_unused",
                                         options=opts))
    await expect_denied(f"call {other} poll", session.call(domain_uri(other, "poll"), {}))
    await expect_denied(f"call {other} register", session.call(domain_uri(other, "register"), probe_inventory()))
    await expect_denied("call reconciler sync", session.call("sdio.coordinator.v1.sync_intents", {}))
    await expect_denied("call flow_status", session.call("sdio.coordinator.v1.flow_status", {"flow_uid": "x"}))
    await expect_denied(f"call {other} read_local", session.call(read_local_uri(other), {}))
    await expect_denied("call unrelated URI", session.call("com.example.unrelated", {}))
    await expect_denied("subscribe", session.subscribe(lambda *x: None, "sdio.events"))
    await expect_denied("publish", session.publish("sdio.events", 1, options=PublishOptions(acknowledge=True)))
    # Payload checks inside the coordinator.
    await expect_denied("poll with foreign session_id",
                        session.call(domain_uri(a.domain, "poll"), {"session_id": str(uuid.uuid4()),
                                                                    "sensor_health": [], "route_health": []}),
                        uris=("sdio.error.stale_session",))
    await expect_denied("register with provisional payload",
                        session.call(domain_uri(a.domain, "register"), {"inventory": []}),
                        uris=("sdio.error.invalid",))
    session.leave()
    res["passed"] = all(c["pass"] for c in res["checks"])
    emit(result="probe", **res)
    return 0 if res["passed"] else 1


# ------------------------------------------------------------------- agent
def observation(domain: str, resource: str, boot: str, seq: int) -> dict:
    count = (seq * 7) % 40
    density = "LOW" if count <= 9 else "MEDIUM" if count <= 19 else "HIGH"
    return {"schema": SCHEMA, "resource_id": resource, "domain_id": domain, "boot_id": boot, "sequence": seq,
            "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "vehicle_count": count, "traffic_density": density}


async def agent(a: argparse.Namespace) -> int:
    from autobahn.wamp.types import RegisterOptions

    if a.domain not in SEG:
        sys.exit(f"--domain must be one of {sorted(SEG)}")
    session, details = await connect(a.url, a.ca, a.domain, ticket_from_env(a.ticket_file),
                                     connect_host=a.connect_host)
    emit(event="joined", domain=a.domain, authrole=details.authrole, session=details.session)
    resources = [{"id": r, "kind": "sensor", "capability": CAPABILITY, "schema": SCHEMA, "export": True}
                 for r in a.export]
    resources += [{"id": f"input-{slot}", "kind": "controller-input", "capability": CAPABILITY, "schema": SCHEMA,
                   "slot": slot, "export": False} for slot in a.local]
    instance, boot, seq = str(uuid.uuid4()), str(uuid.uuid4()), 0

    def read_local(payload: Optional[dict] = None, **_kw: Any) -> dict:
        """Spec §8.1: one cached fresh sample, echoed request_id; never a stream."""
        nonlocal seq
        payload = payload or {}
        rid, res = payload.get("request_id"), payload.get("resource_id")
        if res not in a.export:
            return {"request_id": rid, "error": {"code": "sdio.error.denied", "message": None}}
        seq += 1
        return {"request_id": rid, "observation": observation(a.domain, res, boot, seq)}

    await session.register(read_local, read_local_uri(a.domain), options=RegisterOptions(match="exact"))

    async def register() -> tuple[str, float]:
        # The coordinator may join the router after us (e.g. right after a management-plane
        # restart): until it has registered, register fails with wamp.error.no_such_procedure.
        # Not authoritative, so retry instead of exiting; held deadlines are unaffected.
        while True:
            try:
                r = await session.call(domain_uri(a.domain, "register"),
                                       {"agent_instance": instance, "resources": resources})
                return r["session_id"], float(r["poll_interval_seconds"])
            except BaseException as exc:  # noqa: BLE001
                if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                    raise
                emit(event="register-retry", error=err_uri(exc))
                await asyncio.sleep(1.0)

    async def ack(asg: dict, operation: str) -> None:
        try:
            await session.call(domain_uri(a.domain, "ack"), {
                "session_id": sid, "uid": asg["uid"], "revision": asg["revision"], "role": asg["role"],
                "operation": operation, "result": "ok", "reason": None})
        except BaseException as exc:  # noqa: BLE001 - idempotent; retried at the next change
            emit(event="ack-error", operation=operation, flow=asg["uid"], error=err_uri(exc))

    sid, interval = await register()
    if a.poll_interval:
        interval = a.poll_interval
    emit(event="registered", session_id=sid, inventory=[r["id"] for r in resources], poll_interval=interval)

    # (uid, role) -> {"asg", "deadline"(local monotonic)}
    bindings: dict[tuple[str, str], dict[str, Any]] = {}
    end = time.monotonic() + a.duration if a.duration else None
    while end is None or time.monotonic() < end:
        poll_start = time.monotonic()
        health = [{"uid": k[0], "revision": v["asg"]["revision"], "role": k[1], "connected": True,
                   "forwarded_count": 0} if k[1] == "source" else
                  {"uid": k[0], "revision": v["asg"]["revision"], "role": k[1], "accepted_count": 0,
                   "last_valid_sample_age_ms": None} for k, v in sorted(bindings.items())]
        sensors = [{"resource_id": r, "fresh": True, "last_sample_age_ms": 100, "export": True} for r in a.export]
        outcome = "ok"
        try:
            reply = await asyncio.wait_for(session.call(domain_uri(a.domain, "poll"), {
                "session_id": sid, "sensor_health": sensors, "route_health": health}), a.poll_timeout)
        except BaseException as exc:  # noqa: BLE001 - non-authoritative: keep deadlines
            reply, outcome = None, f"exception:{err_uri(exc)}"
        if outcome == "exception:sdio.error.stale_session":
            for key in list(bindings):  # a new registration invalidates every cached assignment
                emit(event="removed", flow=key[0], role=key[1], revision=bindings.pop(key)["asg"]["revision"],
                     reason="re-registration")
            sid, _ = await register()
            emit(event="re-registered", session_id=sid)
        elif reply is not None and reply.get("session_id") == sid:
            current = {(x["uid"], x["role"]): x for x in reply.get("assignments", [])}
            # Removal = absence from a successful poll (spec §8.2): stop, then ACK remove.
            for key in [k for k in bindings if k not in current or current[k]["revision"] != bindings[k]["asg"]["revision"]]:
                old = bindings.pop(key)["asg"]
                emit(event="removed", flow=key[0], role=key[1], revision=old["revision"], reason="absent from poll")
                await ack(old, "remove")
            for key, asg in current.items():
                if key not in bindings:
                    emit(event="install", flow=asg["uid"], role=asg["role"], revision=asg["revision"],
                         target=asg["target_slot"], source=f'{asg["source_domain"]}/{asg["source_resource"]}',
                         ingress=asg["ingress_topic"])
                    bindings[key] = {"asg": asg, "deadline": poll_start + asg["lease_seconds"]}
                    await ack(asg, "install")  # once per install of a revision (spec §8.2)
                else:  # same-revision renewal: extend the deadline, no ACK
                    bindings[key] = {"asg": asg, "deadline": poll_start + asg["lease_seconds"]}
        elif reply is not None:
            outcome = "late-reply-for-old-session"
        now = time.monotonic()
        for key in [k for k, v in bindings.items() if v["deadline"] <= now]:
            emit(event="expired-locally", flow=key[0], role=key[1], revision=bindings.pop(key)["asg"]["revision"])
        if outcome != "ok":
            emit(event="poll-not-authoritative", outcome=outcome)
        emit(event="state", outcome=outcome, active=[
            {"flow": k[0], "role": k[1], "revision": v["asg"]["revision"], "remaining_s": round(v["deadline"] - now, 2)}
            for k, v in sorted(bindings.items())])
        await asyncio.sleep(max(0.0, interval - (time.monotonic() - poll_start)))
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
    ap.add_argument("--export", nargs="*", default=[], help="exported sensor resource ids")
    ap.add_argument("--local", nargs="*", default=[], help="controller-input slots, e.g. upstream-traffic")
    ap.add_argument("--poll-interval", type=float, default=0.0, help="override the coordinator's interval")
    ap.add_argument("--poll-timeout", type=float, default=2.0)
    ap.add_argument("--duration", type=float, default=0.0, help="seconds to run (0 = forever)")
    a = ap.parse_args(argv)
    return asyncio.run(probe(a) if a.mode == "probe" else agent(a))


if __name__ == "__main__":
    raise SystemExit(main())
