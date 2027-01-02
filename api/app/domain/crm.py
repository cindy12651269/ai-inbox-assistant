"""Telling the customer's CRM about an approved reply (task 2.13, ADR 0046). Pure.

`CRMProvider` is all that the rest of the program knows of a CRM. What leaves is in the three small
classes below: an address and a name, one interaction, and the open tasks of the message.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from app.domain.drafts import DraftStatus
from app.domain.form import EMAIL_PATTERN, MAX_EMAIL

CALL_TIMEOUT_S = 10.0  # for one call, from the name lookup to the end of the answer
# No new step is begun after this long. A step is at most four calls, so a sync ends well within LEASE.
WORK_FOR_S = 20.0
# A claim this old was left by a crash.
LEASE = timedelta(minutes=2)
# The pause after each failed attempt: 7 attempts in about 24 hours. The first is long enough for what
# an attempt made, but never heard of, to appear in the CRM's search.
RETRY_AFTER = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=15),
)
MAX_ATTEMPTS = len(RETRY_AFTER) + 1
MAX_RETRY_AFTER = timedelta(hours=24)  # a CRM may ask for no longer pause than this

MIN_TOKEN_CHARS, MAX_TOKEN_CHARS = 20, 512
_EXTERNAL_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_EMAIL = re.compile(EMAIL_PATTERN)

CONTACT, INTERACTION = "contact", "interaction"  # the steps, and `task:<task id>`
CHANNELS = {"email": "Email", "form": "Web form (address not verified)"}


class SyncState(StrEnum):
    PENDING = "pending"
    SYNCING = "syncing"  # claimed by a worker
    SYNCED = "synced"
    FAILED = "failed"  # no attempt is left; an owner may try again
    SKIPPED = "skipped"  # there is nobody to sync


class SkipReason(StrEnum):
    NOT_APPROVED = "not_approved"
    NO_ADDRESS = "no_address"
    AUTOMATED_ADDRESS = "automated_address"


class CrmProblem(StrEnum):
    """Why a call gave no usable answer. The only words about an error that are stored or logged."""

    TIMEOUT = "timeout"
    CONNECT_FAILED = "connect_failed"
    NETWORK_ERROR = "network_error"
    BAD_ANSWER = "bad_answer"  # a success, but without what it should hold
    UNEXPECTED = "unexpected"
    WORKER_STOPPED = "worker_stopped"  # the claim ran out: the last step may have been done


class CrmError(Exception):
    """One call failed. It holds an HTTP status or a problem, and nothing that the CRM said."""

    def __init__(
        self,
        *,
        http_status: int | None = None,
        problem: CrmProblem | None = None,
        retry_after: timedelta | None = None,
    ) -> None:
        super().__init__(f"CRM call failed: {http_status or problem}")
        self.http_status, self.problem, self.retry_after = http_status, problem, retry_after


@dataclass(frozen=True)
class CrmContact:
    email: str = field(repr=False)
    name: str | None = field(repr=False)


@dataclass(frozen=True)
class Interaction:
    """`reference` is ours and the same on every attempt, so that an earlier result can be found."""

    reference: str
    at: datetime
    channel: str
    category: str
    urgency: str
    link: str | None


@dataclass(frozen=True)
class CrmTask:
    reference: str
    at: datetime
    title: str = field(repr=False)  # masked
    urgency: str


class CRMProvider(Protocol):
    """Each call returns the CRM's id, or raises CrmError. None of them may reach the contact."""

    def upsert_contact(self, contact: CrmContact) -> str:
        """Find the contact by address, or create it. Only empty fields are filled."""
        ...

    def log_interaction(self, contact_id: str, interaction: Interaction, *, look_first: bool) -> str:
        """`look_first`: an earlier attempt may have made it; if so, return that one."""
        ...

    def create_task(self, contact_id: str, task: CrmTask, *, look_first: bool) -> str: ...


def may_sync(status: str) -> bool:
    """Whether a reviewer approved the draft. It stays so through a send, whatever that gives."""
    return status not in (DraftStatus.PENDING, DraftStatus.REJECTED)


def retry_at(attempts: int, now: datetime, retry_after: timedelta | None = None) -> datetime | None:
    """When to try again after `attempts` failed ones, or None: that was the last."""
    if attempts >= MAX_ATTEMPTS:
        return None
    asked = min(retry_after or timedelta(), MAX_RETRY_AFTER)
    return now + max(RETRY_AFTER[attempts - 1], asked)


def address_problem(address: str) -> SkipReason | None:
    """Why this is no person's address, or None. Only names that always mean a machine count: an
    info@ or support@ is read by people."""
    address = address.strip()
    if len(address) > MAX_EMAIL or not _EMAIL.fullmatch(address):
        return SkipReason.NO_ADDRESS
    local = re.sub(r"[._-]", "", address.split("@")[0].split("+")[0].lower())
    machine = local in ("mailerdaemon", "postmaster", "bounce", "bounces")
    if machine or re.search(r"^(noreply|donotreply)|(noreply|donotreply)$", local):
        return SkipReason.AUTOMATED_ADDRESS
    return None


def task_step(task_id: uuid.UUID) -> str:
    return f"task:{task_id}"


def checked_id(value: object) -> str:
    """An id as the CRM gave it, if it can only be one: it is stored and put in addresses."""
    text = str(value) if isinstance(value, str | int) and not isinstance(value, bool) else ""
    if not _EXTERNAL_ID.fullmatch(text):
        raise CrmError(problem=CrmProblem.BAD_ANSWER)
    return text


def check_token(token: str) -> None:
    """ValueError, which never quotes the token, if it cannot be one."""
    if not MIN_TOKEN_CHARS <= len(token) <= MAX_TOKEN_CHARS or not re.fullmatch(r"[!-~]+", token):
        raise ValueError(f"must be {MIN_TOKEN_CHARS} to {MAX_TOKEN_CHARS} characters without spaces")
