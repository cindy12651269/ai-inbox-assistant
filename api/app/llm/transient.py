"""Which LLM errors are worth another attempt: the call did not complete (task 1.11, ADR 0019).

A timeout or a connection failure may succeed on retry. A rate limit does not (retrying burns the
quota), a config error never does, and any other error is a bug that a retry would only repeat.
"""

from __future__ import annotations

import httpx
from openai import APIConnectionError

TRANSIENT = (TimeoutError, httpx.TimeoutException, httpx.ConnectError, APIConnectionError)


def is_transient(exc: BaseException) -> bool:
    """True for timeouts and connection failures. `APITimeoutError` is an `APIConnectionError`."""
    return isinstance(exc, TRANSIENT)
