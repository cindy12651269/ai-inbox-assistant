"""Task rules (task 1.9, ADR 0022). Pure: no I/O.

A task is a to-do or a callback request taken from a message, or the marker that a message is
urgent. Its title is free text and may hold personal data, so it is stored masked and never leaves
the system: a Slack notice carries only the task id, kind, urgency and a link.
"""

from __future__ import annotations

from enum import StrEnum

from app.domain.pii import mask

MAX_TITLE = 200


class TaskKind(StrEnum):
    TODO = "todo"
    CALLBACK = "callback"
    URGENT = "urgent"  # a message the flow rated urgent


class TaskStatus(StrEnum):
    OPEN = "open"
    DONE = "done"
    CANCELLED = "cancelled"


class TaskRefused(ValueError):
    """The task or the change is not valid. The message never contains the title."""


def clean_title(title: str) -> str:
    """The title as stored: trimmed, 1 to MAX_TITLE characters, personal data masked."""
    title = title.strip()
    if not title:
        raise TaskRefused("a task needs a title")
    if len(title) > MAX_TITLE:
        raise TaskRefused(f"a task title is at most {MAX_TITLE} characters")
    return mask(title)


def urgent_dedupe_key(message_id: object) -> str:
    """One urgent task per message: this key is unique per org, so a rerun creates no second one."""
    return f"urgent:{message_id}"
