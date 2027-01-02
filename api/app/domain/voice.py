"""The voice agent's three tools (task 3.1, ADR 0049). Pure, and no voice platform is named here:
another one calls the same tools through its own adapter (ADR 0011).

The caller is anonymous and untrusted. What they say reaches us only as the arguments of these tools,
and no argument names an org, a person or a record.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

MAX_BODY_BYTES = 1_000_000  # the message after a call repeats all of it
MAX_CALLS_PER_REQUEST = 10
MAX_TOOL_CALLS = 20  # of one phone call
MAX_TASKS = 3  # of one phone call, next to its one callback request
MAX_PER_MINUTE = 60  # tool calls of one org
MAX_TASKS_PER_HOUR = 30  # of one org
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
# For all tool calls of one request. The gateway waits 10 s, the voice platform 15 s (voice/README.md).
BUDGET_S = 7.0
MAX_QUESTION = 500
MAX_TITLE = 150
MAX_PASSAGES = 3
MAX_PASSAGE = 600  # characters that are read to the agent
_NAMESPACE = uuid.UUID("5b0c6a5e-4a1f-4c0e-9f3d-6d1f0a7c3e10")


class Tool(StrEnum):
    SEARCH = "search_knowledge_base"
    TASK = "create_task"
    HANDOFF = "request_human_handoff"


class Outcome(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    CREATED = "created"
    EXISTS = "exists"  # the call already asked for a person
    INVALID = "invalid"
    UNKNOWN_TOOL = "unknown_tool"
    LIMITED = "limited"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"


class EndedBy(StrEnum):
    CALLER = "caller_ended"
    ASSISTANT = "assistant_ended"
    SILENCE = "silence"
    TIME_LIMIT = "time_limit"
    ERROR = "error"
    OTHER = "other"


class HandoffReason(StrEnum):
    ASKED = "caller_asked"
    NO_ANSWER = "no_answer"
    COMPLAINT = "complaint"


@dataclass(frozen=True)
class ToolCall:
    """One call of a tool, as an adapter read it. `ref` is the platform's id of it."""

    ref: str
    name: str
    arguments: dict[str, Any] | None  # None: they could not be read


@dataclass(frozen=True)
class ToolRequest:
    call_ref: str  # the platform's id of the phone call
    calls: Sequence[ToolCall]


@dataclass(frozen=True)
class CallEnded:
    """The end of a call, without a word of it. The transcript and the summary are #37's: they get
    fields here and are stored by `services.voice.end_call`."""

    call_ref: str
    ended_by: EndedBy
    seconds: int | None
    cost_usd: Decimal | None  # None: the platform gave none, which is not the same as 0


@dataclass(frozen=True)
class Answer:
    ref: str
    text: str
    ok: bool


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _words(limit: int) -> Any:
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=limit)]


class SearchArgs(_Args):
    question: _words(MAX_QUESTION)


class TaskArgs(_Args):
    title: _words(MAX_TITLE)


class HandoffArgs(_Args):
    # One of a few words, never the caller's own: an urgent task carries nothing they said.
    model_config = ConfigDict(strict=False)  # the word arrives as a string
    reason: HandoffReason


ARGUMENTS: dict[Tool, type[_Args]] = {
    Tool.SEARCH: SearchArgs,
    Tool.TASK: TaskArgs,
    Tool.HANDOFF: HandoffArgs,
}


def read_tool(call: ToolCall) -> tuple[Tool, _Args] | Outcome:
    """The tool and its checked arguments, or why not. Nothing of the arguments is in the answer."""
    try:
        tool = Tool(call.name)
    except ValueError:
        return Outcome.UNKNOWN_TOOL
    try:
        return tool, ARGUMENTS[tool].model_validate(call.arguments)
    except ValidationError:
        return Outcome.INVALID


# What the agent is told. Fixed sentences: none quotes the caller, an error or a setting.
SENTENCES: dict[Outcome, str] = {
    Outcome.NOT_FOUND: "The knowledge base has nothing about this. Say so, and offer a call back.",
    Outcome.CREATED: "Saved. A person will look at it.",
    Outcome.EXISTS: "A person was already asked to call back.",
    Outcome.INVALID: "That could not be used. Ask the caller to put it in fewer words.",
    Outcome.UNKNOWN_TOOL: "That is not possible here.",
    Outcome.LIMITED: "No more requests can be taken right now. Ask the caller to write an email instead.",
    Outcome.TIMEOUT: "The search took too long. Offer that a person calls back.",
    Outcome.UNAVAILABLE: "That did not work. Say so, and do not say that it was done.",
}
CALLBACK = "Saved. A person will call back. The call is not transferred."
REPEATED_SEARCH = "This was already answered. Search again if it is still needed."
GOOD = frozenset({Outcome.FOUND, Outcome.NOT_FOUND, Outcome.CREATED, Outcome.EXISTS})


def sentence(tool: Tool | None, outcome: Outcome) -> str:
    if tool is Tool.HANDOFF and outcome is Outcome.CREATED:
        return CALLBACK
    return SENTENCES[outcome]


def one_line(text: str, limit: int) -> str:
    """Text without line breaks or control characters, cut to `limit`."""
    kept = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)
    return " ".join(kept.split())[:limit]


def passages_text(texts: Sequence[str]) -> str:
    return "From the knowledge base: " + " | ".join(one_line(t, MAX_PASSAGE) for t in texts)


_REFERENCE = re.compile(r"[0-9a-fA-F-]{36}")


def task_title(said: str) -> str:
    return f"Phone call, caller not verified: {one_line(said, MAX_TITLE)}"


def callback_title(reason: HandoffReason, call_ref: str) -> str:
    """The platform's id of the call is how a person finds the number: we do not store it."""
    why = {
        HandoffReason.ASKED: "asked for a person",
        HandoffReason.NO_ANSWER: "got no answer",
        HandoffReason.COMPLAINT: "has a complaint",
    }[reason]
    where = f" (call {call_ref})" if _REFERENCE.fullmatch(call_ref) else ""
    return f"Call back a phone caller who {why}{where}"


def call_id(org_id: str, platform: str, call_ref: str) -> uuid.UUID:
    """Our own id of a phone call: always the same one, and the platform's cannot be read from it."""
    return uuid.uuid5(_NAMESPACE, f"{org_id}\n{platform}\n{call_ref}")


def tool_call_id(call: uuid.UUID, ref: str) -> uuid.UUID:
    return uuid.uuid5(call, f"tool\n{ref}")


def result_id(tool_call: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(tool_call, "result")


def ended_id(call: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(call, "ended")


def task_key(call: uuid.UUID, tool_call: uuid.UUID) -> str:
    """At most 80 characters, the column's size."""
    return f"voice:{call}:{tool_call}"


def handoff_key(call: uuid.UUID) -> str:
    """One callback request for each phone call."""
    return f"voice:{call}:handoff"
