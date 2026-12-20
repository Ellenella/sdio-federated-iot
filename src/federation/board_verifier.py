"""Board eligibility for isolated and integrated profiles.

Integrated rules (skills: sdio-ubuntu-management step 6, spec §12):
- operator-owned mapping (scope, managed UID, external board ID) required;
- evidence comes ONLY from ``refresh()`` (periodic management tick, off the
  MQTT path); request paths (poll/discover/snapshot) read the cache and never
  call the provider;
- refresh at most every ``refresh_interval_s``; evidence expires
  ``evidence_ttl_s`` after the START of the observation that produced it;
- soft failure never refreshes/extends evidence (existing evidence still
  expires on schedule);
- definite offline / mismatch / not-found invalidates immediately and bumps
  the key's epoch so recovery requires a fresh route revision;
- grants are capped by remaining proof in whole seconds; 0 means no grant;
- integrated never silently downgrades to isolated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Protocol

from federation.clocks import MonoClock, SystemClocks
from federation.contracts import (
    BOARD_EVIDENCE_TTL_S,
    BOARD_REFRESH_INTERVAL_S,
    AdmittedBoardIdentity,
    BoardMapping,
    ResourceKey,
    RunProfile,
)
from federation.errors import BoardIneligibleError

UNLIMITED_S = 10**9


class EvidenceStatus(str, Enum):
    MATCHED = "matched"          # provider + live authenticated board agree
    SOFT_FAILURE = "soft_failure"  # timeout/transport error: no refresh
    OFFLINE = "offline"          # board definitely not live
    NOT_FOUND = "not_found"      # managed resource / board absent
    MISMATCH = "mismatch"        # identity disagrees with mapping


@dataclass(frozen=True)
class EvidenceObservation:
    status: EvidenceStatus
    provider_scope: str = ""
    managed_uid: str = ""
    external_board_id: str = ""
    authenticated_board_id: str = ""
    detail: str = ""
    # Monotonic time at which the observation STARTED, when it was made earlier
    # than refresh() (background observer). Evidence age counts from here.
    observed_mono: Optional[float] = None
    # Reporting only (never used as proof on their own):
    #   provisioning_state: Crossplane Device view, e.g. "ready", "not-ready", "absent"
    #   operational_state:  IoTronic board view, e.g. "online", "offline", "unknown"
    provisioning_state: str = ""
    operational_state: str = ""


class BoardEvidenceSource(Protocol):
    """Read-only adapter over provider/live board evidence."""

    def observe(self, mapping: BoardMapping) -> EvidenceObservation: ...


@dataclass
class BoardVerifier:
    profile: RunProfile
    evidence_source: Optional[BoardEvidenceSource] = None
    clock: MonoClock = field(default_factory=SystemClocks)
    refresh_interval_s: float = BOARD_REFRESH_INTERVAL_S
    evidence_ttl_s: float = BOARD_EVIDENCE_TTL_S
    _cache: dict[tuple[str, str], AdmittedBoardIdentity] = field(default_factory=dict)
    _last_attempt: dict[tuple[str, str], float] = field(default_factory=dict)
    _epoch: dict[tuple[str, str], int] = field(default_factory=dict)
    _last_status: dict[tuple[str, str], str] = field(default_factory=dict)
    _last_obs: dict[tuple[str, str], tuple[EvidenceObservation, float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.profile, RunProfile):
            raise BoardIneligibleError(f"unknown profile: {self.profile!r}")
        if self.profile is RunProfile.INTEGRATED and self.evidence_source is None:
            raise BoardIneligibleError(
                "integrated profile requires a BoardEvidenceSource (no silent downgrade)"
            )

    @property
    def integrated(self) -> bool:
        return self.profile is RunProfile.INTEGRATED

    # -- lifecycle --------------------------------------------------------
    def clear_live_proof(self) -> None:
        """Restart discards live proof; fresh evidence required."""
        self._cache.clear()
        self._last_attempt.clear()
        for k in list(self._epoch):
            self._epoch[k] += 1

    def invalidate(self, key: ResourceKey, reason: str = "operator") -> None:
        k = key.as_tuple()
        self._cache.pop(k, None)
        self._epoch[k] = self._epoch.get(k, 0) + 1
        self._last_status[k] = f"invalidated: {reason}"

    def epoch(self, key: ResourceKey) -> int:
        return self._epoch.get(key.as_tuple(), 0)

    def last_status(self, key: ResourceKey) -> str:
        return self._last_status.get(key.as_tuple(), "never observed")

    # -- refresh (management tick only) -----------------------------------
    def refresh(self, key: ResourceKey, mapping: Optional[BoardMapping]) -> None:
        if not self.integrated:
            return
        k = key.as_tuple()
        if mapping is None or mapping.resource_key != key:
            if k in self._cache:
                self.invalidate(key, "mapping removed")
            return
        start = self.clock.monotonic()
        last = self._last_attempt.get(k)
        if last is not None and start - last < self.refresh_interval_s:
            return
        self._last_attempt[k] = start
        assert self.evidence_source is not None
        try:
            obs = self.evidence_source.observe(mapping)
        except Exception as exc:  # noqa: BLE001 - adapter error is a soft failure
            obs = EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail=f"adapter error: {type(exc).__name__}")

        if obs.observed_mono is not None:
            if obs.observed_mono > start:
                obs = EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail="observation from the future")
            elif start - obs.observed_mono >= self.evidence_ttl_s:
                obs = EvidenceObservation(EvidenceStatus.SOFT_FAILURE,
                                          provisioning_state=obs.provisioning_state,
                                          operational_state="unknown",
                                          detail="latest observation older than evidence TTL")
            else:
                start = obs.observed_mono  # evidence age counts from the observation start
        self._last_obs[k] = (obs, start)

        if obs.status is EvidenceStatus.SOFT_FAILURE:
            self._last_status[k] = f"soft failure; evidence not refreshed ({obs.detail})" if obs.detail \
                else "soft failure; evidence not refreshed"
            return
        if obs.status is not EvidenceStatus.MATCHED:
            self.invalidate(key, f"{obs.status.value}: {obs.detail}" if obs.detail else obs.status.value)
            return
        if (obs.provider_scope, obs.managed_uid, obs.external_board_id) != mapping.identity_tuple():
            self.invalidate(key, "definite identity mismatch")
            return
        # Assumption to verify at the provider gate: the authenticated live
        # board identity equals the external board ID recorded by the provider.
        if obs.authenticated_board_id != mapping.external_board_id:
            self.invalidate(key, "authenticated board identity mismatch")
            return
        self._cache[k] = AdmittedBoardIdentity(
            provider_scope=obs.provider_scope,
            managed_uid=obs.managed_uid,
            external_board_id=obs.external_board_id,
            authenticated_board_id=obs.authenticated_board_id,
            evidence_mono=start,
            expires_mono=start + self.evidence_ttl_s,
            epoch=self._epoch.get(k, 0),
        )
        self._last_status[k] = "matched"

    # -- read-only checks (request paths) ---------------------------------
    def eligible(self, key: ResourceKey, mapping: Optional[BoardMapping]) -> Optional[AdmittedBoardIdentity]:
        """Raise unless eligible. Never calls the provider. None in isolated."""
        if not self.integrated:
            return None
        if mapping is None:
            raise BoardIneligibleError(f"no operator boardMapping for {key.domain_id}/{key.resource_id}")
        if mapping.resource_key != key:
            raise BoardIneligibleError("boardMapping resource key mismatch")
        ev = self._cache.get(key.as_tuple())
        if ev is None:
            raise BoardIneligibleError(f"no current board evidence ({self.last_status(key)})")
        if (ev.provider_scope, ev.managed_uid, ev.external_board_id) != mapping.identity_tuple():
            raise BoardIneligibleError("cached evidence does not match current mapping")
        if ev.remaining_whole_seconds(self.clock.monotonic()) <= 0:
            raise BoardIneligibleError("board evidence expired")
        return ev

    # Backwards-compatible name.
    ensure_eligible = eligible

    def board_report(self, key: ResourceKey, mapping: Optional[BoardMapping]) -> dict:
        """Operator view, cache only (never calls the provider). Provisioning and
        operational state are reported separately; only ``eligible`` is proof."""
        k = key.as_tuple()
        last = self._last_obs.get(k)
        now = self.clock.monotonic()
        try:
            ev = self.eligible(key, mapping)
            eligible, why = ev is not None or not self.integrated, "eligible"
        except BoardIneligibleError as exc:
            eligible, why = False, str(exc)
        return {
            "domain_id": key.domain_id,
            "resource_id": key.resource_id,
            "profile": self.profile.value,
            "mapped": mapping is not None,
            "provisioning_state": last[0].provisioning_state if last else "never observed",
            "operational_state": last[0].operational_state if last else "never observed",
            "last_observation": last[0].status.value if last else None,
            "last_observation_detail": last[0].detail if last else "",
            "last_observation_age_s": None if last is None else round(now - last[1], 1),
            "eligible": eligible,
            "eligibility_reason": why,
            "evidence_remaining_s": self.remaining_grant_seconds(key, mapping) if self.integrated else None,
            "epoch": self.epoch(key),
            "last_status": self.last_status(key),
        }

    def remaining_grant_seconds(self, key: ResourceKey, mapping: Optional[BoardMapping] = None,
                                *, expected_epoch: Optional[int] = None) -> int:
        if not self.integrated:
            return UNLIMITED_S
        ev = self._cache.get(key.as_tuple())
        if ev is None:
            return 0
        if mapping is not None and (ev.provider_scope, ev.managed_uid, ev.external_board_id) != mapping.identity_tuple():
            return 0
        if expected_epoch is not None and ev.epoch != expected_epoch:
            return 0
        return ev.remaining_whole_seconds(self.clock.monotonic())


def min_safe_evidence_ttl(observer_interval_s: float, tick_interval_s: float, *, poll_interval_s: float = 2.0,
                          poll_latency_s: float = 1.0, observation_budget_s: float = 1.0) -> float:
    """Smallest evidence TTL that keeps a SOURCE lease longer than one agent poll when
    evidence comes from a background observer (R10 run 20261220T152037Z: a 6 s TTL gave
    ~1 s source leases and revision churn).

    worst evidence age at grant = observer period + observation duration + tick;
    destination lease = int(TTL - age); source lease <= destination lower deadline
    (minus poll latency) minus the A/B poll gap (< one poll); the source must still
    outlast one more poll; +1 s for whole-second flooring."""
    age = observer_interval_s + observation_budget_s + tick_interval_s
    return age + poll_latency_s + poll_interval_s + poll_interval_s + 1.0


@dataclass
class StaticEvidenceSource:
    """Isolated-test double. NOT R09/R10 evidence."""

    observation: Optional[EvidenceObservation] = None
    calls: int = 0

    def observe(self, mapping: BoardMapping) -> EvidenceObservation:
        self.calls += 1
        if self.observation is None:
            return EvidenceObservation(EvidenceStatus.SOFT_FAILURE, detail="no observation configured")
        return self.observation


def matched(mapping_scope: str, managed_uid: str, external_board_id: str,
            authenticated_board_id: Optional[str] = None) -> EvidenceObservation:
    return EvidenceObservation(
        EvidenceStatus.MATCHED,
        provider_scope=mapping_scope,
        managed_uid=managed_uid,
        external_board_id=external_board_id,
        authenticated_board_id=authenticated_board_id or external_board_id,
    )
