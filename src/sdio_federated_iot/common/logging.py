"""JSON-lines event log in the spec §14.3 schema.

Every record has ``ts_utc``, ``monotonic_ms`` (host-local, never compared
across hosts), ``host``, ``component``, ``domain``, ``event``, ``level`` and
``run_id``; callers add the optional correlation fields.  Field names that
look like credentials are refused so a secret cannot be logged by accident.
"""

from __future__ import annotations

import json
import socket
import sys
from typing import IO, Any

from .clock import Clock

REQUIRED_KEYS = (
    "ts_utc",
    "monotonic_ms",
    "host",
    "component",
    "domain",
    "event",
    "level",
    "run_id",
)
LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR"})
_FORBIDDEN_KEY_PARTS = ("password", "secret", "token", "ticket", "private_key", "credential")


def _utc_text(clock: Clock) -> str:
    return clock.utc_now().isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventLogger:
    def __init__(
        self,
        *,
        component: str,
        domain: str,
        run_id: str,
        clock: Clock,
        stream: IO[str] | None = None,
        host: str | None = None,
    ) -> None:
        self._component = component
        self._domain = domain
        self._run_id = run_id
        self._clock = clock
        self._stream = stream if stream is not None else sys.stdout
        self._host = host if host is not None else socket.gethostname()

    def emit(self, event: str, *, level: str = "INFO", **fields: Any) -> dict[str, Any]:
        if level not in LEVELS:
            raise ValueError(f"unknown log level {level!r}")
        for key in fields:
            lowered = key.lower()
            if key in REQUIRED_KEYS or any(p in lowered for p in _FORBIDDEN_KEY_PARTS):
                raise ValueError(f"log field {key!r} is reserved or credential-like")
        record: dict[str, Any] = {
            "ts_utc": _utc_text(self._clock),
            "monotonic_ms": int(self._clock.monotonic() * 1000),
            "host": self._host,
            "component": self._component,
            "domain": self._domain,
            "event": event,
            "level": level,
            "run_id": self._run_id,
        }
        record.update({k: v for k, v in fields.items() if v is not None})
        self._stream.write(json.dumps(record, separators=(",", ":"), default=str) + "\n")
        self._stream.flush()
        return record
