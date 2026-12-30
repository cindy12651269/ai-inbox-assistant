"""Store one web form submission (task 2.7, ADR 0032): once, however often it arrives.

The sender's address is whatever was typed: unverified. A form message is stored with
`source="form"`, which the send layer refuses to send to and which gets no contact memory.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models import Message
from app.domain.form import LIMIT_WINDOW, PER_ORG, PER_SENDER, SAME_CONTENT_WINDOW, same_text
from app.domain.mail import InboundMessage
from app.services.ingest import Admission, Batch, store_messages

FORM = "form"  # both `messages.provider` and `messages.source`
ACTOR = "system:form"
# The first key of a two-key advisory lock, unlike the usage cap's.
_LOCK_CLASS = 0x464D

STORED, DUPLICATE, CONFLICT, LIMITED = "stored", "duplicate", "conflict", "limited"


@dataclass(frozen=True)
class Outcome:
    result: str
    retry_after_s: int = 0  # with LIMITED


def _lock_org(session: Session, org_id: str) -> None:
    """Until the transaction ends: two submissions of one org are decided one after the other."""
    if session.get_bind().dialect.name == "postgresql":
        statement = text("SELECT pg_advisory_xact_lock(:class, hashtext(:org))")
        session.execute(statement, {"class": _LOCK_CLASS, "org": org_id})


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at


def _content(sender: str, subject: str, body: str) -> tuple[str, str, str]:
    # As stored: ingest drops NUL characters, which Postgres text cannot hold.
    return sender.lower(), same_text(subject.replace("\x00", "")), same_text(body.replace("\x00", ""))


class _Decision:
    """The checks, in this order: the same id, the same content, then the limits. A retry of a
    stored submission is therefore answered even at the limit."""

    def __init__(self, session: Session, org_id: str, message: InboundMessage) -> None:
        self._session, self._org_id, self._message = session, org_id, message
        self.outcome = Outcome(STORED)

    def _forms(self, *where):
        return select(Message).where(Message.org_id == self._org_id, Message.provider == FORM, *where)

    def _duplicate(self, of: Message, by_content: bool) -> Admission:
        self.outcome = Outcome(DUPLICATE)
        return Admission(
            store=False,
            refs={"duplicates_content": int(by_content), "duplicate_of": str(of.id)},
        )

    def _refuse(self, outcome: Outcome) -> Admission:
        self.outcome = outcome
        return Admission(store=False, quiet=True)

    def _wait_for_room(self, now: datetime, limit: int, *where) -> int:
        """0 if there is room, else the seconds until the oldest of the window leaves it."""
        count, oldest = self._session.execute(
            select(func.count(), func.min(Message.received_at)).where(
                Message.org_id == self._org_id,
                Message.provider == FORM,
                Message.received_at > now - LIMIT_WINDOW,
                *where,
            )
        ).one()
        if count < limit:
            return 0
        return max(1, int((_utc(oldest) + LIMIT_WINDOW - now).total_seconds()) + 1)

    def __call__(self) -> Admission:
        session, message, now = self._session, self._message, self._message.received_at
        _lock_org(session, self._org_id)
        wanted = _content(message.sender, message.subject, message.body)

        same_id = session.scalar(self._forms(Message.provider_id == message.provider_id))
        if same_id is not None:
            if _content(same_id.sender, same_id.subject, same_id.body) == wanted:
                return self._duplicate(same_id, by_content=False)
            return self._refuse(Outcome(CONFLICT))  # never dropped as if it had been stored

        recent = self._forms(
            Message.sender == message.sender, Message.received_at > now - SAME_CONTENT_WINDOW
        )
        for row in session.scalars(recent):
            if _content(row.sender, row.subject, row.body) == wanted:
                return self._duplicate(row, by_content=True)

        wait = max(
            self._wait_for_room(now, PER_SENDER, Message.sender == message.sender),
            self._wait_for_room(now, PER_ORG),
        )
        return self._refuse(Outcome(LIMITED, wait)) if wait else Admission()


def take_submission(
    session: Session,
    *,
    org_id: str,
    form_id: str,
    email: str,
    subject: str,
    body: str,
    now: datetime,
) -> Outcome:
    """The session is bound to `org_id`, which comes from the server's settings. Commits."""
    message = InboundMessage(
        provider_id=form_id,
        thread_id=form_id,
        sender=email.strip().lower(),
        subject=subject,
        body=body,
        received_at=now,
    )
    decision = _Decision(session, org_id, message)
    store_messages(
        session,
        lambda: Batch(FORM, (FORM,), [message]),
        org_id=org_id,
        entity=f"provider:{FORM}",
        source=FORM,
        actor=ACTOR,
        admit=decision,
    )
    return decision.outcome
