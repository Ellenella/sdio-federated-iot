"""Agent-facing wire payloads, implementation specification v1.0 §7–§8 (sdio-spec-v1).

Pure functions: strict validation of agent requests and construction of coordinator
replies. The rules mirror Windows A's shared models (``common/control.py``,
``common/models.py`` on main) and are tested against the shared fixtures in
``tests/fixtures/contracts``:

- exact keys (unknown keys rejected, amendment A7), strict JSON types (no bool-as-int,
  no string numbers), canonical identifiers, canonical domains, UUID session/request ids;
- inventory: kinds ``sensor`` / ``controller-input`` only; a controller-input needs a slot
  and is never exported; only controller-inputs carry a slot (spec §8.1);
- assignments: canonical §7.1 topics, lease 1..10 (zero => omitted, A3), max age 1..5,
  no credentials (spec §8.2).

Every violation raises ``WireError`` with a project error code (``sdio.error.*``).
Internal names (flow_uid, route_revision, destination_target, exportable) stay inside the
coordinator; this module is the only place where they meet the wire names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from federation.contracts import (
    CANONICAL_DOMAINS,
    CAPABILITY_VEHICLE_COUNT,
    KIND_CONTROLLER_INPUT,
    KIND_SENSOR,
    OBSERVATION_SCHEMA,
    POLL_INTERVAL_S,
    RouteAssignment,
)

ERR_INVALID = "sdio.error.invalid"
ERR_DENIED = "sdio.error.denied"
ERR_UNAVAILABLE = "sdio.error.unavailable"
ERR_STALE_SESSION = "sdio.error.stale_session"
ERR_STALE_REVISION = "sdio.error.stale_revision"
ERR_SLOT_CONFLICT = "sdio.error.slot_conflict"
ERR_TIMEOUT = "sdio.error.timeout"
ERROR_CODES = frozenset({ERR_INVALID, ERR_DENIED, ERR_UNAVAILABLE, ERR_STALE_SESSION,
                         ERR_STALE_REVISION, ERR_SLOT_CONFLICT, ERR_TIMEOUT})
ACK_RESULTS = frozenset({"ok", "invalid", "denied", "unavailable", "stale_session",
                         "stale_revision", "slot_conflict", "timeout"})

MAX_INVENTORY_RESOURCES = 16
MAX_HEALTH_ENTRIES = 16
MAX_ASSIGNMENTS = 16
MAX_DISCOVERED_RESOURCES = 16
MAX_AGE_MS = 24 * 60 * 60 * 1000
MAX_REASON_LEN = 256

_IDENTIFIER_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FLOW_UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


class WireError(ValueError):
    """A payload that violates sdio-spec-v1; ``code`` is the project error URI."""

    def __init__(self, message: str, code: str = ERR_INVALID) -> None:
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------- primitives
def _obj(value: Any, what: str, required: set[str], optional: frozenset[str] = frozenset()) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise WireError(f"{what} must be an object")
    keys = set(value)
    missing = required - keys
    if missing:
        raise WireError(f"{what}: missing {sorted(missing)}")
    extra = keys - required - optional
    if extra:
        raise WireError(f"{what}: unknown keys {sorted(extra)}")
    return value


def _ident(v: Any, what: str) -> str:
    if not isinstance(v, str) or not 1 <= len(v) <= 64 or _IDENTIFIER_RE.fullmatch(v) is None:
        raise WireError(f"{what} must be a lowercase identifier")
    return v


def _domain(v: Any, what: str) -> str:
    if not isinstance(v, str) or v not in CANONICAL_DOMAINS:
        raise WireError(f"{what} must be one of {sorted(CANONICAL_DOMAINS)}")
    return v


def _flow_uid(v: Any, what: str = "uid") -> str:
    if not isinstance(v, str) or _FLOW_UID_RE.fullmatch(v) is None:
        raise WireError(f"{what} must be a topic-safe flow uid")
    return v


def _uuid(v: Any, what: str) -> str:
    if not isinstance(v, str) or _UUID_RE.fullmatch(v.lower()) is None:
        raise WireError(f"{what} must be a canonical UUID")
    return v.lower()


def _bool(v: Any, what: str) -> bool:
    if not isinstance(v, bool):
        raise WireError(f"{what} must be a boolean")
    return v


def _int(v: Any, what: str, lo: int, hi: Optional[int] = None) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo or (hi is not None and v > hi):
        raise WireError(f"{what} must be an integer in [{lo}, {hi if hi is not None else 'inf'}]")
    return v


def _opt_age(v: Any, what: str) -> Optional[int]:
    return None if v is None else _int(v, what, 0, MAX_AGE_MS)


def _list(v: Any, what: str, max_len: int, min_len: int = 0) -> list[Any]:
    if not isinstance(v, list) or not min_len <= len(v) <= max_len:
        raise WireError(f"{what} must be a list of {min_len}..{max_len} items")
    return v


def _schema(v: Any) -> str:
    if v != OBSERVATION_SCHEMA:
        raise WireError(f"schema must be {OBSERVATION_SCHEMA}")
    return OBSERVATION_SCHEMA


def _capability(v: Any) -> str:
    if v != CAPABILITY_VEHICLE_COUNT:
        raise WireError(f"capability must be {CAPABILITY_VEHICLE_COUNT}")
    return CAPABILITY_VEHICLE_COUNT


def _host(v: Any) -> str:
    if not isinstance(v, str) or not v or len(v) > 253:
        raise WireError("host must be a hostname")
    labels = v.rstrip(".").split(".")
    if any(_HOST_LABEL_RE.fullmatch(lbl) is None for lbl in labels):
        import ipaddress
        try:
            ipaddress.ip_address(v)
        except ValueError:
            raise WireError("host must be a hostname or IP address") from None
    return v


def _unique(values: list[str], what: str) -> None:
    if len(values) != len(set(values)):
        raise WireError(f"{what} must not contain duplicates")


# ------------------------------------------------------------------ topics (§7.1)
def local_observation_topic(domain_id: str, resource_id: str) -> str:
    return f"domains/{_domain(domain_id, 'domain')}/resources/{_ident(resource_id, 'resource')}/observations"


def peer_ingress_topic(target_domain: str, source_domain: str, uid: str, revision: int) -> str:
    _int(revision, "revision", 1)
    return (f"domains/{_domain(target_domain, 'target_domain')}/federation/ingress/"
            f"{_domain(source_domain, 'source_domain')}/{_flow_uid(uid)}/{revision}")


# ---------------------------------------------------------- register (§8.1)
_RESOURCE_REQ = {"id", "kind", "capability", "schema", "export"}


def parse_registration(payload: Any) -> tuple[str, list[dict[str, Any]]]:
    """Return (agent_instance, internal inventory). Internal items use the coordinator's
    names: resource_id, kind, exportable, metadata{capability, schema[, slot]}."""
    p = _obj(payload, "registration", {"agent_instance", "resources"})
    instance = _uuid(p["agent_instance"], "agent_instance")
    items = _list(p["resources"], "resources", MAX_INVENTORY_RESOURCES, min_len=1)
    out: list[dict[str, Any]] = []
    for raw in items:
        r = _obj(raw, "resource", _RESOURCE_REQ, frozenset({"slot"}))
        rid = _ident(r["id"], "resource id")
        kind = r["kind"]
        if kind not in (KIND_SENSOR, KIND_CONTROLLER_INPUT):
            raise WireError(f"unknown resource kind: {kind!r}")
        export = _bool(r["export"], "export")
        slot = r.get("slot")
        meta: dict[str, Any] = {"capability": _capability(r["capability"]), "schema": _schema(r["schema"])}
        if kind == KIND_CONTROLLER_INPUT:
            if slot is None:
                raise WireError("controller-input resources require a slot")
            if export:
                raise WireError("controller-input resources cannot be exported")
            meta["slot"] = _ident(slot, "slot")
        elif slot is not None:
            raise WireError("only controller-input resources carry a slot")
        out.append({"resource_id": rid, "kind": kind, "exportable": export, "metadata": meta})
    _unique([i["resource_id"] for i in out], "resources ids")
    return instance, out


def registration_response(session_id: str) -> dict[str, Any]:
    return {"session_id": session_id, "poll_interval_seconds": POLL_INTERVAL_S}


# ------------------------------------------------------------- poll (§8.2)
@dataclass(frozen=True)
class PollRequest:
    session_id: str
    sensor_health: tuple[dict[str, Any], ...]
    route_health: tuple[dict[str, Any], ...]


def parse_poll(payload: Any) -> PollRequest:
    p = _obj(payload, "poll", {"session_id", "sensor_health", "route_health"})
    sid = _uuid(p["session_id"], "session_id")
    sensors: list[dict[str, Any]] = []
    for raw in _list(p["sensor_health"], "sensor_health", MAX_HEALTH_ENTRIES):
        h = _obj(raw, "sensor_health item", {"resource_id", "fresh", "last_sample_age_ms", "export"})
        sensors.append({"resource_id": _ident(h["resource_id"], "resource_id"), "fresh": _bool(h["fresh"], "fresh"),
                        "last_sample_age_ms": _opt_age(h["last_sample_age_ms"], "last_sample_age_ms"),
                        "export": _bool(h["export"], "export")})
    routes: list[dict[str, Any]] = []
    for raw in _list(p["route_health"], "route_health", MAX_HEALTH_ENTRIES):
        if not isinstance(raw, Mapping):
            raise WireError("route_health item must be an object")
        role = raw.get("role")
        if role == "source":
            h = _obj(raw, "source route_health", {"uid", "revision", "role", "connected", "forwarded_count"})
            routes.append({"uid": _flow_uid(h["uid"]), "revision": _int(h["revision"], "revision", 1),
                           "role": role, "connected": _bool(h["connected"], "connected"),
                           "forwarded_count": _int(h["forwarded_count"], "forwarded_count", 0)})
        elif role == "destination":
            h = _obj(raw, "destination route_health",
                     {"uid", "revision", "role", "accepted_count", "last_valid_sample_age_ms"})
            routes.append({"uid": _flow_uid(h["uid"]), "revision": _int(h["revision"], "revision", 1),
                           "role": role, "accepted_count": _int(h["accepted_count"], "accepted_count", 0),
                           "last_valid_sample_age_ms": _opt_age(h["last_valid_sample_age_ms"],
                                                                "last_valid_sample_age_ms")})
        else:
            raise WireError("route_health role must be source or destination")
    _unique([s["resource_id"] for s in sensors], "sensor_health ids")
    _unique([f"{r['uid']}/{r['role']}" for r in routes], "route_health uid/role pairs")
    return PollRequest(sid, tuple(sensors), tuple(routes))


def assignment_to_wire(a: RouteAssignment, *, peer_endpoint: tuple[str, int], max_age_seconds: int) -> dict[str, Any]:
    """Spec §8.2 assignment. The coordinator fills topics, peer endpoint and max age (A4);
    no credentials and no internal fields (offer_seq, admitted board tuple) are exposed."""
    lease = _int(a.lease_seconds, "lease_seconds", 1, 10)
    host, port = peer_endpoint
    return {
        "uid": _flow_uid(a.flow_uid),
        "generation": _int(a.flow_generation, "generation", 0),
        "revision": _int(a.route_revision, "revision", 1),
        "role": a.role.value,
        "source_domain": _domain(a.source_domain, "source_domain"),
        "source_resource": _ident(a.source_resource, "source_resource"),
        "target_domain": _domain(a.destination_domain, "target_domain"),
        "target_slot": _ident(a.destination_target, "target_slot"),
        "schema": _schema(a.schema),
        "source_topic": local_observation_topic(a.source_domain, a.source_resource),
        "peer_endpoint": {"host": _host(host), "port": _int(port, "port", 1, 65535)},
        "ingress_topic": peer_ingress_topic(a.destination_domain, a.source_domain, a.flow_uid, a.route_revision),
        "max_age_seconds": _int(max_age_seconds, "max_age_seconds", 1, 5),
        "lease_seconds": lease,
    }


def poll_response(session_id: str, assignments: list[dict[str, Any]]) -> dict[str, Any]:
    if len(assignments) > MAX_ASSIGNMENTS:
        raise WireError("too many assignments", ERR_UNAVAILABLE)
    return {"session_id": session_id, "assignments": assignments}


# -------------------------------------------------------------- ack (§8.2)
def parse_ack(payload: Any) -> dict[str, Any]:
    p = _obj(payload, "ack", {"session_id", "uid", "revision", "role", "operation", "result"},
             frozenset({"reason"}))
    role = p["role"]
    if role not in ("source", "destination"):
        raise WireError("role must be source or destination")
    op = p["operation"]
    if op not in ("install", "remove"):
        raise WireError("operation must be install or remove")
    result = p["result"]
    if result not in ACK_RESULTS:
        raise WireError(f"unknown ack result: {result!r}")
    reason = p.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_REASON_LEN):
        raise WireError("reason must be a string of at most 256 characters or null")
    return {"session_id": _uuid(p["session_id"], "session_id"), "uid": _flow_uid(p["uid"]),
            "revision": _int(p["revision"], "revision", 1), "role": role, "operation": op,
            "result": result, "reason": reason}


# --------------------------------------------------------- discover (§8.1)
def parse_discovery(payload: Any) -> dict[str, Any]:
    p = _obj(payload, "discovery", {"session_id", "source_domain", "capability", "schema"})
    return {"session_id": _uuid(p["session_id"], "session_id"),
            "source_domain": _domain(p["source_domain"], "source_domain"),
            "capability": _capability(p["capability"]), "schema": _schema(p["schema"])}


def discovered_resource(domain_id: str, resource_id: str, available: bool) -> dict[str, Any]:
    return {"domain_id": domain_id, "resource_id": resource_id, "capability": CAPABILITY_VEHICLE_COUNT,
            "schema": OBSERVATION_SCHEMA, "available": bool(available)}


# --------------------------------------------------------- snapshot (§8.1)
def parse_snapshot(payload: Any) -> dict[str, Any]:
    p = _obj(payload, "snapshot", {"session_id", "source_domain", "resource_id", "request_id"})
    return {"session_id": _uuid(p["session_id"], "session_id"),
            "source_domain": _domain(p["source_domain"], "source_domain"),
            "resource_id": _ident(p["resource_id"], "resource_id"),
            "request_id": _uuid(p["request_id"], "request_id")}


def read_local_request(resource_id: str, request_id: str) -> dict[str, Any]:
    return {"resource_id": _ident(resource_id, "resource_id"), "request_id": _uuid(request_id, "request_id")}


def snapshot_ok(request_id: str, observation: Mapping[str, Any]) -> dict[str, Any]:
    return {"request_id": request_id, "observation": dict(observation)}


def snapshot_error(request_id: str, code: str, message: Optional[str] = None) -> dict[str, Any]:
    if code not in ERROR_CODES:
        code = ERR_UNAVAILABLE
    return {"request_id": request_id, "error": {"code": code, "message": message}}


def density_for(count: int) -> str:
    return "LOW" if count <= 9 else "MEDIUM" if count <= 19 else "HIGH"


def parse_observation(raw: Any, *, domain_id: str, resource_id: str, now_utc: Optional[datetime] = None,
                      max_age_s: float = 5.0, max_future_s: float = 1.0) -> dict[str, Any]:
    """Spec §7.2 observation, bound to the expected source and fresh (§8.1 snapshot)."""
    o = _obj(raw, "observation", {"schema", "resource_id", "domain_id", "boot_id", "sequence", "observed_at",
                                  "vehicle_count", "traffic_density"})
    _schema(o["schema"])
    if o["domain_id"] != domain_id or o["resource_id"] != resource_id:
        raise WireError("observation does not come from the requested resource", ERR_DENIED)
    _uuid(o["boot_id"], "boot_id")
    _int(o["sequence"], "sequence", 0)
    count = _int(o["vehicle_count"], "vehicle_count", 0, 100)
    if o["traffic_density"] != density_for(count):
        raise WireError("traffic_density does not match vehicle_count")
    ts = o["observed_at"]
    if not isinstance(ts, str):
        raise WireError("observed_at must be an RFC3339 string")
    try:
        at = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        raise WireError("observed_at must be an RFC3339 timestamp") from None
    if at.tzinfo is None or at.utcoffset() != timedelta(0):
        raise WireError("observed_at must be UTC")
    now = now_utc or datetime.now(timezone.utc)
    age = (now - at).total_seconds()
    if age > max_age_s or age < -max_future_s:
        raise WireError(f"observation not fresh (age {age:.1f} s)", ERR_UNAVAILABLE)
    return dict(o)


def parse_read_local_reply(reply: Any, *, request_id: str, domain_id: str, resource_id: str,
                           now_utc: Optional[datetime] = None) -> dict[str, Any]:
    """read_local result = SnapshotResponse shape: request_id + exactly one of observation/error."""
    r = _obj(reply, "read_local reply", {"request_id"}, frozenset({"observation", "error"}))
    if _uuid(r["request_id"], "request_id") != request_id:
        raise WireError("read_local request_id mismatch", ERR_DENIED)
    if ("observation" in r) == ("error" in r):
        raise WireError("read_local reply needs exactly one of observation or error")
    if "error" in r:
        e = _obj(r["error"], "error", {"code"}, frozenset({"message"}))
        if e["code"] not in ERROR_CODES:
            raise WireError(f"unknown error code: {e['code']!r}")
        msg = e.get("message")
        if msg is not None and (not isinstance(msg, str) or len(msg) > MAX_REASON_LEN):
            raise WireError("error message must be a short string or null")
        raise WireError("source agent returned an error", e["code"])
    return parse_observation(r["observation"], domain_id=domain_id, resource_id=resource_id, now_utc=now_utc)
