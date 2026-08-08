"""Safe, retry-owner-aware errors for LIVE provider adapters.

Provider adapters classify failures but never retry them.  Temporal is the
single retry owner for network Activities, so callers can use ``retryable`` to
configure an Activity policy without an adapter creating hidden duplicate
requests.
"""

from __future__ import annotations

from enum import StrEnum


class LiveProviderErrorCategory(StrEnum):
    INPUT = "INPUT"
    SAFETY = "SAFETY"
    AUTHENTICATION = "AUTHENTICATION"
    RATE_LIMIT = "RATE_LIMIT"
    UPSTREAM_TRANSIENT = "UPSTREAM_TRANSIENT"
    UPSTREAM_PERMANENT = "UPSTREAM_PERMANENT"
    UPSTREAM_PROTOCOL = "UPSTREAM_PROTOCOL"
    NOT_FETCHABLE = "NOT_FETCHABLE"


class LiveProviderError(RuntimeError):
    """A redacted Provider boundary error with a stable machine code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        category: LiveProviderErrorCategory,
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        self.code = code
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        super().__init__(message)


def input_error(code: str, message: str) -> LiveProviderError:
    return LiveProviderError(
        code,
        message,
        category=LiveProviderErrorCategory.INPUT,
        retryable=False,
    )


def safety_error(code: str, message: str) -> LiveProviderError:
    return LiveProviderError(
        code,
        message,
        category=LiveProviderErrorCategory.SAFETY,
        retryable=False,
    )
