"""The one place that talks to the network for the accounting step (ADR 0048): one request, at most
10 seconds, no redirect followed. Nothing of a request or an answer is logged or put in an error."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

from app.domain.accounting import AccountingProblem, SyncError
from app.send.deadline import DeadlineExceeded, call_with_deadline

TIMEOUT_S = 10.0
MAX_ANSWER_BYTES = 8_000_000

Transport = Callable[[], httpx.BaseTransport]
OVER_HTTP: Transport = httpx.HTTPTransport


@dataclass(frozen=True)
class Answer:
    status: int
    data: dict[str, Any] | None = field(repr=False)  # None: not a JSON object


def exchange(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, str] | None = None,
    content: bytes | None = None,
    timeout_s: float = TIMEOUT_S,
    transport: Transport = OVER_HTTP,
) -> Answer:
    """One request. The transport alone: it follows no redirect, and writes no log line with the
    address, which holds the company id and the query."""
    request = httpx.Request(
        method,
        url,
        params=params,
        content=content,
        headers={"accept": "application/json", "user-agent": "ai-inbox-accounting/1", **headers},
        extensions={"timeout": httpx.Timeout(timeout_s).as_dict()},
    )
    with transport() as opened:
        response = opened.handle_request(request)
        response.request = request
        try:
            size, chunks = 0, []
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_ANSWER_BYTES:
                    return Answer(response.status_code, None)
                chunks.append(chunk)
        finally:
            response.close()
    try:
        data = json.loads(b"".join(chunks), parse_float=Decimal)
    except (ValueError, RecursionError):
        data = None
    return Answer(response.status_code, data if isinstance(data, dict) else None)


def limited[T](call: Callable[[], T], timeout_s: float, key: str) -> T:
    """Run `call` for at most `timeout_s`, and turn what goes wrong into a code."""
    try:
        return call_with_deadline(call, timeout_s, f"accounting:{key}")
    except AccountingProblem:
        raise
    except (DeadlineExceeded, httpx.TimeoutException):
        error = SyncError.TIMEOUT
    except httpx.ConnectError:
        error = SyncError.CONNECT_FAILED
    except httpx.HTTPError:
        error = SyncError.NETWORK_ERROR
    except Exception:  # its words could hold a token or a value
        error = SyncError.UNEXPECTED
    raise AccountingProblem(error)
