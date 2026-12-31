"""Which LLM errors are worth another attempt: the call did not complete (task 1.11, ADR 0019).

A timeout or a connection failure may succeed on retry. A rate limit does not (retrying burns the
quota), a config error never does, and any other error is a bug that a retry would only repeat.

The background worker also asks whether an error says the provider is down, whatever the message
(task 2.5, ADR 0029), and how long the provider asked it to wait.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx
from openai import APIConnectionError, APITimeoutError

from app.llm.base import LLMRateLimited, LLMUnreachable

# `TimeoutError` covers `LLMTimeout`.
TRANSIENT = (TimeoutError, httpx.TimeoutException, httpx.ConnectError, APIConnectionError, LLMUnreachable)


def is_transient(exc: BaseException) -> bool:
    """True for timeouts and connection failures. `APITimeoutError` is an `APIConnectionError`."""
    return isinstance(exc, TRANSIENT)


_UNAVAILABLE = frozenset({429, 502, 503, 504, 529})  # 529: the Claude API is overloaded


def _response(exc: BaseException):
    return getattr(exc, "response", None)


def is_provider_wide(exc: BaseException) -> bool:
    """True if no message can be at fault: a rate limit, no connection, or a gateway that says the
    service is unavailable. A timeout on a request already sent is not: one long email can cause it."""
    if isinstance(exc, LLMRateLimited | LLMUnreachable | httpx.ConnectError | httpx.ConnectTimeout):
        return True
    if isinstance(exc, APIConnectionError) and not isinstance(exc, APITimeoutError):
        return True
    return getattr(_response(exc), "status_code", None) in _UNAVAILABLE


def retry_after_s(exc: BaseException) -> float | None:
    """Seconds from the Retry-After header of the error or of the one it was raised from."""
    for error in (exc, exc.__cause__):
        headers = getattr(_response(error), "headers", None)
        value = headers.get("retry-after") if headers is not None else None
        if value is None:
            continue
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError):
                return None
        return max(seconds, 0.0) if seconds == seconds else None  # nan is not a wait
    return None
