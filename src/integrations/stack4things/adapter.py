"""Stack4Things / Crossplane board evidence for BoardVerifier (integrated profile).

Three separate states, never conflated:
- provisioning state: the Crossplane ``Device`` (cluster-scoped,
  ``iot.s4t.crossplane.io/v1alpha1``) Ready/Synced and the IoTronic board UUID the
  provider recorded in ``spec.forProvider.uuid`` (R09 review: Ready only proves
  the board EXISTS);
- operational state: IoTronic ``GET /v1/boards/{uuid}`` ``status`` (online/offline)
  read with the least-privileged ``sdio-reader`` identity;
- flow state: SDIO route lifecycle (coordinator, not here).

Authorization at the SDIO boundary (the upstream IoTronic build does NOT scope
board reads by project, see docs/ubuntu/provider-review.md): a mapping is only
ever observed if its managed UID is the ``metadata.uid`` of an operator-allowlisted
Device AND its board ID equals the UUID that Device's provider recorded. Both are
checked on EVERY observation, before any IoTronic request is made.

All calls are read-only. Network/API calls run on the background observer thread
(``BackgroundEvidenceSource``), never on the coordinator's single writer thread
and never on the MQTT path. Credentials are held in memory only and never logged.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from federation.board_verifier import EvidenceObservation, EvidenceStatus
from federation.clocks import MonoClock, SystemClocks
from federation.contracts import S4T_PROVIDER_SCOPE, BoardMapping, ResourceKey
from federation.errors import BoardMappingRejectedError

log = logging.getLogger("sdio.s4t")

DEVICE_RESOURCE = "devices.iot.s4t.crossplane.io"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


def is_board_uuid(value: str) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.match(value))


# --------------------------------------------------------------------------
# Errors from the read sources (mapped to evidence statuses by the source).
# --------------------------------------------------------------------------
class SourceUnavailable(Exception):
    """Timeout, connection failure, 5xx or unparsable answer: transient."""


class SourceAuthFailed(Exception):
    """Credentials rejected (401/403 after one re-authentication)."""


class BoardNotFound(Exception):
    """IoTronic answered 404 for the board UUID."""


class Secret:
    """String that never shows up in repr/str/logs."""

    __slots__ = ("_v",)

    def __init__(self, value: str) -> None:
        if not value:
            raise ValueError("empty secret")
        self._v = value

    def reveal(self) -> str:
        return self._v

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__


# --------------------------------------------------------------------------
# Provisioning state: Crossplane Device (read-only, own ServiceAccount)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class DeviceState:
    name: str
    uid: str
    board_uuid: str
    ready: Optional[bool]
    synced: Optional[bool]
    generation: int
    deleting: bool

    @property
    def provisioning_state(self) -> str:
        if self.deleting:
            return "deleting"
        if not self.board_uuid:
            return "not-created"
        return "ready" if self.ready else "not-ready"

    @classmethod
    def from_object(cls, obj: Mapping[str, Any]) -> "DeviceState":
        md = obj.get("metadata") or {}
        conds = {c.get("type"): c.get("status") for c in (obj.get("status") or {}).get("conditions") or []}

        def tri(v: Optional[str]) -> Optional[bool]:
            return None if v is None else v == "True"

        return cls(
            name=str(md.get("name", "")),
            uid=str(md.get("uid", "")),
            board_uuid=str(((obj.get("spec") or {}).get("forProvider") or {}).get("uuid") or ""),
            ready=tri(conds.get("Ready")),
            synced=tri(conds.get("Synced")),
            generation=int(md.get("generation") or 0),
            deleting=bool(md.get("deletionTimestamp")),
        )


class DeviceReader(Protocol):
    def get(self, name: str) -> Optional[DeviceState]: ...


@dataclass
class KubectlDeviceReader:
    """``kubectl get devices.iot.s4t.crossplane.io <name>`` with a kubeconfig whose
    ServiceAccount may only get/list/watch Devices (kubernetes/rbac/board-reader.yaml)."""

    kubeconfig: str
    timeout_s: float = 4.0
    kubectl: str = "kubectl"

    def get(self, name: str) -> Optional[DeviceState]:
        if not _DNS_LABEL_RE.match(name):
            raise ValueError("invalid Device name")
        argv = [self.kubectl, "--kubeconfig", self.kubeconfig, f"--request-timeout={int(self.timeout_s)}s",
                "get", DEVICE_RESOURCE, name, "-o", "json"]
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout_s + 2)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise SourceUnavailable(f"kubectl: {type(exc).__name__}") from exc
        if p.returncode != 0:
            if "NotFound" in p.stderr or "not found" in p.stderr:
                return None
            if "Forbidden" in p.stderr or "Unauthorized" in p.stderr:
                raise SourceAuthFailed("kubectl: Device read not authorized")
            raise SourceUnavailable("kubectl: Device read failed")
        try:
            return DeviceState.from_object(json.loads(p.stdout))
        except (ValueError, TypeError) as exc:
            raise SourceUnavailable("kubectl: unparsable Device") from exc


# --------------------------------------------------------------------------
# Operational state: IoTronic via Keystone (read-only identity)
# --------------------------------------------------------------------------
HttpResponse = tuple[int, Mapping[str, str], bytes]
Opener = Callable[[urllib.request.Request, float], HttpResponse]


def _urllib_open(req: urllib.request.Request, timeout: float) -> HttpResponse:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed http URLs from config
            return r.status, dict(r.headers), r.read(1 << 20)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), b""


@dataclass
class IoTronicReader:
    keystone_url: str        # e.g. http://10.43.93.50:5000/v3  (node-local ClusterIP)
    iotronic_url: str        # e.g. http://10.43.161.156         (node-local ClusterIP)
    username: str
    project: str
    password: Secret
    domain: str = "default"
    timeout_s: float = 3.0
    opener: Opener = _urllib_open
    clock: Callable[[], float] = time.monotonic
    _token: Optional[Secret] = field(default=None, repr=False)
    _token_until: float = 0.0
    calls: int = 0           # IoTronic requests actually sent (evidence/tests)

    def _send(self, req: urllib.request.Request) -> HttpResponse:
        try:
            return self.opener(req, self.timeout_s)
        except (urllib.error.URLError, OSError, ValueError) as exc:  # timeout/refused/DNS
            raise SourceUnavailable(type(exc).__name__) from exc

    def _authenticate(self) -> None:
        body = {"auth": {
            "identity": {"methods": ["password"], "password": {"user": {
                "name": self.username, "domain": {"id": self.domain}, "password": self.password.reveal()}}},
            "scope": {"project": {"name": self.project, "domain": {"id": self.domain}}}}}
        req = urllib.request.Request(self.keystone_url.rstrip("/") + "/auth/tokens",
                                     data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        status, headers, _ = self._send(req)
        if status in (401, 403):
            raise SourceAuthFailed(f"keystone: HTTP {status}")
        if status != 201:
            raise SourceUnavailable(f"keystone: HTTP {status}")
        tok = next((v for k, v in headers.items() if k.lower() == "x-subject-token"), "")
        if not tok:
            raise SourceUnavailable("keystone: no token in response")
        self._token = Secret(tok)
        self._token_until = self.clock() + 1800.0  # re-auth well before the default 1 h expiry

    def get_board(self, board_uuid: str) -> Mapping[str, Any]:
        if not is_board_uuid(board_uuid):
            raise ValueError("board id is not a UUID")
        for attempt in (1, 2):
            if self._token is None or self.clock() >= self._token_until:
                self._authenticate()
            assert self._token is not None
            req = urllib.request.Request(f"{self.iotronic_url.rstrip('/')}/v1/boards/{board_uuid}",
                                         headers={"X-Auth-Token": self._token.reveal(),
                                                  "Accept": "application/json"})
            self.calls += 1
            status, _, body = self._send(req)
            if status in (401, 403) and attempt == 1:
                self._token = None  # expired/revoked token: re-authenticate once
                continue
            if status in (401, 403):
                raise SourceAuthFailed(f"iotronic: HTTP {status}")
            if status == 404:
                raise BoardNotFound(board_uuid)
            if status != 200:
                raise SourceUnavailable(f"iotronic: HTTP {status}")
            try:
                data = json.loads(body)
            except ValueError as exc:
                raise SourceUnavailable("iotronic: unparsable body") from exc
            if not isinstance(data, Mapping):
                raise SourceUnavailable("iotronic: unexpected body")
            return data
        raise SourceUnavailable("unreachable")  # pragma: no cover


class BoardReader(Protocol):
    def get_board(self, board_uuid: str) -> Mapping[str, Any]: ...


# --------------------------------------------------------------------------
# Authorization: operator allowlist + provider-recorded binding
# --------------------------------------------------------------------------
@dataclass
class S4TMappingAuthority:
    """Decides which (resource -> board) mappings may exist and be observed."""

    devices: DeviceReader
    allowed_devices: Sequence[str]
    _uid_to_name: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for n in self.allowed_devices:
            if not _DNS_LABEL_RE.match(n):
                raise ValueError(f"invalid allowlisted Device name {n!r}")
        self.allowed_devices = tuple(self.allowed_devices)

    def resolve(self, device_name: str, expected_board_id: Optional[str] = None) -> tuple[str, str, str]:
        """Operator mapping request -> (provider_scope, managed_uid, external_board_id).
        The identity always comes from the Device itself, never from the caller."""
        if device_name not in self.allowed_devices:
            raise BoardMappingRejectedError("device is not on the operator allowlist")
        try:
            dev = self.devices.get(device_name)
        except (SourceUnavailable, SourceAuthFailed) as exc:
            raise BoardMappingRejectedError(f"cannot verify Device: {exc}") from exc
        if dev is None:
            raise BoardMappingRejectedError("Device not found")
        if dev.deleting:
            raise BoardMappingRejectedError("Device is being deleted")
        if not is_board_uuid(dev.board_uuid):
            raise BoardMappingRejectedError("Device has no provider-recorded board UUID yet")
        if not dev.ready:
            raise BoardMappingRejectedError("Device is not Ready (provisioning incomplete)")
        if expected_board_id is not None and expected_board_id != dev.board_uuid:
            raise BoardMappingRejectedError("board ID does not match the provider-recorded board for this Device")
        self._uid_to_name[dev.uid] = dev.name
        return S4T_PROVIDER_SCOPE, dev.uid, dev.board_uuid

    def device_for(self, managed_uid: str) -> Optional[DeviceState]:
        """Allowlisted Device whose metadata.uid == managed_uid, else None.
        Raises SourceUnavailable/SourceAuthFailed if Devices cannot be read."""
        name = self._uid_to_name.get(managed_uid)
        if name in self.allowed_devices:
            dev = self.devices.get(name)  # type: ignore[arg-type]
            if dev is not None and dev.uid == managed_uid:
                return dev
        for n in self.allowed_devices:
            dev = self.devices.get(n)
            if dev is not None:
                self._uid_to_name[dev.uid] = n
                if dev.uid == managed_uid:
                    return dev
        return None


# --------------------------------------------------------------------------
# Evidence source
# --------------------------------------------------------------------------
@dataclass
class S4TEvidenceSource:
    authority: S4TMappingAuthority
    boards: BoardReader
    clock: MonoClock = field(default_factory=SystemClocks)

    def observe(self, mapping: BoardMapping) -> EvidenceObservation:
        t0 = self.clock.monotonic()

        def obs(status: EvidenceStatus, detail: str, prov: str = "", oper: str = "", auth_id: str = "") -> EvidenceObservation:
            return EvidenceObservation(status, provider_scope=mapping.provider_scope, managed_uid=mapping.managed_uid,
                                       external_board_id=mapping.external_board_id, authenticated_board_id=auth_id,
                                       detail=detail, observed_mono=t0, provisioning_state=prov, operational_state=oper)

        # 1. SDIO-boundary authorization, before any IoTronic request.
        if mapping.provider_scope != S4T_PROVIDER_SCOPE:
            return obs(EvidenceStatus.MISMATCH, "foreign provider scope", "unauthorized", "not queried")
        if not is_board_uuid(mapping.external_board_id):
            return obs(EvidenceStatus.MISMATCH, "board id is not a UUID", "unauthorized", "not queried")
        try:
            dev = self.authority.device_for(mapping.managed_uid)
        except SourceAuthFailed as exc:
            return obs(EvidenceStatus.SOFT_FAILURE, f"Device read not authorized ({exc})", "unknown", "not queried")
        except SourceUnavailable as exc:
            return obs(EvidenceStatus.SOFT_FAILURE, f"Device read failed ({exc})", "unknown", "not queried")
        if dev is None:
            return obs(EvidenceStatus.MISMATCH, "managed UID is not an allowlisted Device", "unauthorized", "not queried")
        prov = dev.provisioning_state
        if dev.board_uuid != mapping.external_board_id:
            return obs(EvidenceStatus.MISMATCH, "board ID differs from the provider-recorded board", prov, "not queried")
        if prov != "ready":
            return obs(EvidenceStatus.OFFLINE, f"Device provisioning {prov}", prov, "not queried")

        # 2. Operational state from IoTronic (Ready alone is never proof).
        try:
            board = self.boards.get_board(mapping.external_board_id)
        except BoardNotFound:
            return obs(EvidenceStatus.NOT_FOUND, "IoTronic board not found", prov, "absent")
        except SourceAuthFailed as exc:
            log.error("IoTronic authentication failed (%s); board evidence will expire", exc)
            return obs(EvidenceStatus.SOFT_FAILURE, f"IoTronic auth failed ({exc})", prov, "unknown")
        except SourceUnavailable as exc:
            return obs(EvidenceStatus.SOFT_FAILURE, f"IoTronic unavailable ({exc})", prov, "unknown")
        if board.get("uuid") != mapping.external_board_id:
            return obs(EvidenceStatus.MISMATCH, "IoTronic returned a different board", prov, "mismatch")
        status = str(board.get("status") or "unknown")
        if status != "online":
            return obs(EvidenceStatus.OFFLINE, f"IoTronic board {status}", prov, status)
        if not board.get("session"):
            return obs(EvidenceStatus.OFFLINE, "IoTronic board online without a WAMP session", prov, "online-no-session")
        return obs(EvidenceStatus.MATCHED, "online", prov, "online", auth_id=str(board["uuid"]))


@dataclass
class BackgroundEvidenceSource:
    """Runs ``inner.observe`` on its own thread every ``interval_s`` for every mapping
    BoardVerifier asked about recently; ``observe`` only returns the cached result.
    Results carry ``observed_mono`` (observation start), so BoardVerifier ages them
    correctly and treats anything older than the TTL as a soft failure."""

    inner: Any
    interval_s: float = 2.0
    clock: MonoClock = field(default_factory=SystemClocks)
    forget_after_s: float = 30.0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _targets: dict[tuple, tuple[BoardMapping, float]] = field(default_factory=dict)
    _results: dict[tuple, EvidenceObservation] = field(default_factory=dict)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: Optional[threading.Thread] = None

    @staticmethod
    def _key(m: BoardMapping) -> tuple:
        return (m.resource_key.as_tuple(), m.identity_tuple())

    def observe(self, mapping: BoardMapping) -> EvidenceObservation:
        k = self._key(mapping)
        with self._lock:
            self._targets[k] = (mapping, self.clock.monotonic())
            res = self._results.get(k)
        if res is None:
            return EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail="no observation yet",
                                       provisioning_state="pending", operational_state="pending")
        return res

    def poll_once(self) -> None:
        now = self.clock.monotonic()
        with self._lock:
            for k in [k for k, (_, seen) in self._targets.items() if now - seen > self.forget_after_s]:
                self._targets.pop(k, None)
                self._results.pop(k, None)
            targets = [m for m, _ in self._targets.values()]
        for m in targets:
            t0 = self.clock.monotonic()
            try:
                res = self.inner.observe(m)
            except Exception as exc:  # noqa: BLE001 - adapter bug must not kill the observer
                log.exception("evidence observation failed")
                res = EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail=f"adapter error: {type(exc).__name__}",
                                          observed_mono=t0, provisioning_state="unknown", operational_state="unknown")
            if res.observed_mono is None:
                res = dataclasses.replace(res, observed_mono=t0)
            with self._lock:
                if self._key(m) in self._targets:
                    self._results[self._key(m)] = res

    def start(self) -> "BackgroundEvidenceSource":
        def loop() -> None:
            while not self._stop.is_set():
                started = time.monotonic()
                self.poll_once()
                self._stop.wait(max(0.1, self.interval_s - (time.monotonic() - started)))
        self._thread = threading.Thread(target=loop, name="sdio-board-evidence", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


def read_secret_file(path: str) -> Secret:
    """0600 file, first line. Refuses group/world-readable files."""
    import os
    import stat

    st = os.stat(path)
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(f"{path} must not be group/world accessible")
    with open(path, encoding="utf-8") as fh:
        return Secret(fh.readline().strip())


# --------------------------------------------------------------------------
# Legacy pieces kept for inventory scans and the "unwired never admits" test.
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ProviderInventory:
    """Sanitized inventory of an installed provider: no secrets."""

    installed: bool
    crd_names: tuple[str, ...] = ()
    package_or_image_refs: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    profile_ready_for_r09: bool = False


class KubernetesReadAPI(Protocol):
    def get_crds(self) -> list[str]: ...

    def get_packages_or_deployments(self) -> list[Mapping[str, Any]]: ...


@dataclass
class ReadOnlyBoardAdapter:
    """Null evidence source: every observation is a soft failure, so nothing is
    ever admitted. Use S4TEvidenceSource for the real provider."""

    def observe(self, mapping: BoardMapping) -> EvidenceObservation:
        _ = mapping
        return EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail="null adapter (no evidence source configured)")


@dataclass
class InventoryScanner:
    """Read-only cluster scan for provider presence."""

    api: KubernetesReadAPI

    def scan(self) -> ProviderInventory:
        try:
            crds = tuple(sorted(self.api.get_crds()))
        except Exception as exc:  # noqa: BLE001
            return ProviderInventory(installed=False, notes=(f"CRD list failed: {exc}",))
        s4t_crds = tuple(n for n in crds if n.endswith(".s4t.crossplane.io"))
        try:
            refs = tuple(str(r.get("image") or r.get("package") or r.get("name") or r)
                         for r in self.api.get_packages_or_deployments())
            extra: tuple[str, ...] = ()
        except Exception as exc:  # noqa: BLE001
            refs, extra = (), (f"package/deploy scan failed: {exc}",)
        notes = ["read-only scan only; no provider writes performed", *extra]
        if not s4t_crds:
            notes.append("no Stack4Things CRDs detected on this cluster")
        return ProviderInventory(installed=bool(s4t_crds), crd_names=s4t_crds,
                                 package_or_image_refs=refs, notes=tuple(notes))


@dataclass
class KubectlReadAPI:
    """Thin kubectl wrapper for the read-only gate-0 inventory (no writes)."""

    def get_crds(self) -> list[str]:
        out = subprocess.check_output(
            ["kubectl", "get", "crds", "-o", "custom-columns=NAME:.metadata.name", "--no-headers"], text=True)
        return [line.strip() for line in out.splitlines() if line.strip()]

    def get_packages_or_deployments(self) -> list[Mapping[str, Any]]:
        try:
            out = subprocess.check_output(["kubectl", "get", "providers.pkg.crossplane.io", "-o", "json"],
                                          text=True, stderr=subprocess.DEVNULL)
            return [{"name": i.get("metadata", {}).get("name"), "package": (i.get("spec") or {}).get("package")}
                    for i in json.loads(out).get("items") or []]
        except (subprocess.CalledProcessError, FileNotFoundError, ValueError):
            return []


__all__ = [
    "BackgroundEvidenceSource", "BoardNotFound", "DeviceState", "IoTronicReader", "KubectlDeviceReader",
    "S4TEvidenceSource", "S4TMappingAuthority", "Secret", "SourceAuthFailed", "SourceUnavailable",
    "InventoryScanner", "KubectlReadAPI", "ReadOnlyBoardAdapter", "ResourceKey", "is_board_uuid", "read_secret_file",
]
