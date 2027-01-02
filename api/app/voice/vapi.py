"""Vapi's server messages (task 3.1, ADR 0049): the only module that knows their names.

Read on 2027-01-02: https://docs.vapi.ai/server-url/server-authentication, /server-url/events,
/server-url/end-of-call-report and /tools/custom-tools, and the schemas of https://api.vapi.ai/api-json.

Each request is signed with an HMAC credential in Vapi's default format: SHA-256, hex, of
`<x-timestamp>.<raw body>`, the time in milliseconds. Vapi sends no id of the request itself, so a
replay within the tolerance is caught by the ids in the signed body (`services.voice`).

Of a message only the fields below are kept. The transcript, the recording's address and the caller's
number are in it too, and are dropped here.
"""

from __future__ import annotations

import hmac
import json
import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, Field, ValidationError

from app.domain.form import TOLERANCE_S, signed
from app.domain.voice import MAX_CALLS_PER_REQUEST, Answer, CallEnded, EndedBy, ToolCall, ToolRequest

PLATFORM = "vapi"
_MILLISECONDS = re.compile(r"[0-9]{13}")
_MAX_SECONDS = 43_200  # the longest call Vapi allows

_ENDED = {
    "customer-ended-call": EndedBy.CALLER,
    "assistant-ended-call": EndedBy.ASSISTANT,
    "assistant-said-end-call-phrase": EndedBy.ASSISTANT,
    "assistant-ended-call-with-hangup-task": EndedBy.ASSISTANT,
    "assistant-ended-call-after-message-spoken": EndedBy.ASSISTANT,
    "silence-timed-out": EndedBy.SILENCE,
    "exceeded-max-duration": EndedBy.TIME_LIMIT,
}


class InvalidMessage(ValueError):
    """Signed, but not a message in the documented format. Says nothing of its content."""


def verified(secret: str, headers: Mapping[str, str], body: bytes, *, now_s: float) -> bool:
    timestamp = headers.get("x-timestamp", "")
    if not _MILLISECONDS.fullmatch(timestamp):
        return False
    expected, given = signed(secret, timestamp, body), headers.get("x-signature", "")
    if not hmac.compare_digest(expected.encode(), given.encode("utf-8", "replace")):
        return False
    return abs(now_s - int(timestamp) / 1000) <= TOLERANCE_S


_Ref = Annotated[str, Field(pattern=r"^[\x21-\x7e]{1,128}$")]


class _Function(BaseModel):
    name: str
    # The guide shows an object, the API's schema says a string of JSON. Both are taken.
    arguments: Any = None


class _Call(BaseModel):
    id: _Ref


class _ToolCall(BaseModel):
    id: _Ref
    function: _Function


class _ToolCalls(BaseModel):
    call: _Call
    toolCallList: Annotated[list[_ToolCall], Field(min_length=1, max_length=MAX_CALLS_PER_REQUEST)]


class _EndOfCall(BaseModel):
    call: _Call
    endedReason: Any = None
    startedAt: Any = None
    endedAt: Any = None
    cost: Any = None


class _Type(BaseModel):
    type: str


class _Body[T: BaseModel](BaseModel):
    message: T


def read(body: bytes) -> ToolRequest | CallEnded | None:
    """What a verified body asks for. None: a message that we do not use."""
    try:
        kind = _Body[_Type].model_validate_json(body).message.type
        if kind == "tool-calls":
            asked = _Body[_ToolCalls].model_validate_json(body).message
            return ToolRequest(asked.call.id, [_tool_call(c) for c in asked.toolCallList])
        if kind == "end-of-call-report":
            ended = _Body[_EndOfCall].model_validate_json(body).message
            return CallEnded(
                ended.call.id,
                _ended_by(ended.endedReason),
                _seconds(ended.startedAt, ended.endedAt),
                _cost(ended.cost),
            )
    except ValidationError:
        raise InvalidMessage("not a message in the documented format") from None
    return None


def _tool_call(call: _ToolCall) -> ToolCall:
    arguments = call.function.arguments
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, RecursionError):
            arguments = None
    return ToolCall(call.id, call.function.name, arguments if isinstance(arguments, dict) else None)


def _ended_by(reason: Any) -> EndedBy:
    if not isinstance(reason, str):
        return EndedBy.OTHER
    return _ENDED.get(reason) or (EndedBy.ERROR if "error" in reason else EndedBy.OTHER)


def _seconds(started: Any, ended: Any) -> int | None:
    try:
        seconds = (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds()
    except (TypeError, ValueError):
        return None
    return round(seconds) if 0 <= seconds <= _MAX_SECONDS + 60 else None


def _cost(value: Any) -> Decimal | None:
    """None unless it is a plausible number of dollars: a missing cost is unknown, not 0."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return Decimal(str(value)) if math.isfinite(value) and 0 <= value < 100_000 else None


def answer(answers: Sequence[Answer]) -> dict[str, Any]:
    """Vapi reads results from a 200 only, and tells a failure by the key `error`."""
    return {"results": [{"toolCallId": a.ref, "result" if a.ok else "error": a.text} for a in answers]}
