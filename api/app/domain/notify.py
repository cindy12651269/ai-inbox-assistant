"""What a notification may say (task 1.9, ADR 0022). Pure: no I/O.

A notice is built only from a task id, its kind and urgency, and a link. There is no parameter for a
title, a subject or a sender, so none can leak into Slack by mistake.
"""

from __future__ import annotations

import uuid
from typing import Protocol
from urllib.parse import urlsplit

from app.domain.tasks import TaskKind
from app.domain.triage import UrgencyLevel


class NotifyError(RuntimeError):
    """Sending a notice failed. Carries no URL and no response text: those can hold the secret.

    `delivered_unknown` is True when the notice may have reached Slack anyway (a timeout after the
    request was sent), so it must not be sent again.
    """

    def __init__(self, reason: str, *, status: int | None = None, delivered_unknown: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.delivered_unknown = delivered_unknown


class Notifier(Protocol):
    channel: str

    def post(self, text: str) -> int | None:
        """Deliver one notice and return the HTTP status, or raise NotifyError."""


def valid_webhook_url(value: str) -> bool:
    """Only a Slack incoming webhook: https, hooks.slack.com, no port, no credentials."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == "hooks.slack.com"
        and port is None
        and "@" not in parts.netloc
        and parts.path.startswith("/services/")
        and not parts.fragment
    )


def valid_base_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.netloc) and not parts.query and not parts.fragment


def task_link(base_url: str | None, task_id: uuid.UUID) -> str | None:
    return f"{base_url.rstrip('/')}/tasks/{task_id}" if base_url else None


def notice_text(
    task_id: uuid.UUID, kind: TaskKind | str, urgency: UrgencyLevel | str, link: str | None
) -> str:
    kind, urgency = TaskKind(kind), UrgencyLevel(urgency)
    text = f"New {kind.value} task {task_id} (urgency: {urgency.value})"
    return f"{text} {link}" if link else text
