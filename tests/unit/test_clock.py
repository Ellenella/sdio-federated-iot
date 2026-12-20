"""Unit tests for UTC and monotonic clock abstractions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from sdio_federated_iot.common.clock import Clock, FakeClock, SystemClock


def test_fake_clock_advances_both_domains() -> None:
    start = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    clock = FakeClock(monotonic=100.0, utc=start)
    assert isinstance(clock, Clock)
    clock.advance(2.5)
    assert clock.monotonic() == 102.5
    assert clock.utc_now() == start + timedelta(seconds=2.5)
    assert clock.utc_now().utcoffset() == timedelta(0)


@pytest.mark.parametrize("delta", [-1, -0.001, float("nan"), float("inf"), True])
def test_fake_clock_rejects_invalid_advance(delta: object) -> None:
    clock = FakeClock()
    with pytest.raises(ValueError):
        clock.advance(delta)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "utc",
    [
        datetime(2026, 12, 15, 15, 0),
        datetime(2026, 12, 15, 15, 0, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_fake_clock_requires_aware_utc(utc: datetime) -> None:
    with pytest.raises(ValueError):
        FakeClock(utc=utc)


def test_system_clock_returns_aware_utc_and_monotonic_number() -> None:
    clock = SystemClock()
    utc = clock.utc_now()
    assert utc.tzinfo is not None
    assert utc.utcoffset() == timedelta(0)
    first = clock.monotonic()
    second = clock.monotonic()
    assert isinstance(first, float)
    assert second >= first
