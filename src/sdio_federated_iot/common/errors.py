"""Project error identifiers used by control-plane and adapter boundaries."""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar


class ErrorCode(StrEnum):
    """Wire-level project error URIs from the implementation specification."""

    INVALID = "sdio.error.invalid"
    DENIED = "sdio.error.denied"
    UNAVAILABLE = "sdio.error.unavailable"
    STALE_SESSION = "sdio.error.stale_session"
    STALE_REVISION = "sdio.error.stale_revision"
    SLOT_CONFLICT = "sdio.error.slot_conflict"
    TIMEOUT = "sdio.error.timeout"


class SdioError(Exception):
    """Base error carrying a stable project error URI."""

    code: ClassVar[ErrorCode] = ErrorCode.INVALID

    def __init__(self, message: str = "", *, reason: str | None = None) -> None:
        super().__init__(message or self.code.value)
        self.reason = reason

    @property
    def error_uri(self) -> str:
        return self.code.value


class InvalidError(SdioError):
    code = ErrorCode.INVALID


class DeniedError(SdioError):
    code = ErrorCode.DENIED


class UnavailableError(SdioError):
    code = ErrorCode.UNAVAILABLE


class StaleSessionError(SdioError):
    code = ErrorCode.STALE_SESSION


class StaleRevisionError(SdioError):
    code = ErrorCode.STALE_REVISION


class SlotConflictError(SdioError):
    code = ErrorCode.SLOT_CONFLICT


class TimeoutError(SdioError):
    code = ErrorCode.TIMEOUT
