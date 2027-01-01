"""Stopping the replies by hand (task 2.11, ADR 0039): the org's pause, a contact's pause, an opt-out.

The locks, always in this order, so that a stop either comes before a claim or waits for its commit:

    a send:               the contact's row, then the org's pause (shared), then the draft
    a contact's controls: the contact's row, then its queued drafts
    the org's pause:      the org's pause (exclusive), nothing else
    a CSV import:         its own lock, then the contacts' rows

The org's pause is an advisory lock, because an org that was never paused has no row to lock. Sends
share it, and hold it for the claim only, so a pause waits for milliseconds.

A contact is always the sender of a stored message: no address is taken from a request.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact, DraftRecord, Message, OrgAutomation
from app.domain.send_reasons import reason_refs
from app.send.queue import clear_request, request_refs, stored_request
from app.services.review import NotFound, utc

_LOCK_CLASS = 0x4155  # the first key of a two-key advisory lock, unlike those of the other services
OPTED_OUT = "opted_out"


class Stale(Exception):
    """The org's pause was changed since the caller read it. Nothing was written."""


class NoContact(Exception):
    """There is no contact to pause."""


@dataclass(frozen=True)
class OrgPause:
    paused: bool = False
    changed_by: str | None = None
    changed_at: datetime | None = None
    version: int = 0


def org_pause(session: Session, org_id: str) -> OrgPause:
    """As the database has it now: columns, so nothing comes from the session's memory."""
    row = session.execute(
        select(
            OrgAutomation.paused, OrgAutomation.changed_by, OrgAutomation.changed_at, OrgAutomation.version
        ).where(OrgAutomation.org_id == org_id)
    ).first()
    return OrgPause() if row is None else OrgPause(row[0], row[1], utc(row[2]), row[3])


def hold_org_pause(session: Session, org_id: str, *, exclusive: bool = False) -> None:
    """Until the transaction ends, nobody can change the org's pause. SQLite has one writer anyway."""
    if session.get_bind().dialect.name != "postgresql":
        return
    lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    session.execute(text(f"SELECT {lock}(:class, hashtext(:org))"), {"class": _LOCK_CLASS, "org": org_id})


def set_org_pause(
    session: Session, *, org_id: str, paused: bool, expected_version: int, actor: str, now: datetime
) -> tuple[OrgPause, bool]:
    """Pause or resume the org. Returns the state and whether this call changed it: asking for what
    is already so changes nothing. Raises Stale if it was changed since `expected_version`. Commits."""
    hold_org_pause(session, org_id, exclusive=True)
    current = org_pause(session, org_id)
    if current.paused == paused or current.version != expected_version:
        session.rollback()
        if current.paused == paused:
            return current, False
        raise Stale("sending was paused or resumed meanwhile")
    version = current.version + 1
    session.merge(
        OrgAutomation(org_id=org_id, paused=paused, changed_by=actor, changed_at=now, version=version)
    )
    record(
        session,
        actor=actor,
        action="automation.pause" if paused else "automation.resume",
        entity=f"org:{org_id}",
        refs={"org_id": org_id, "version": version},
    )
    session.commit()
    return OrgPause(paused, actor, now, version), True


def sender_of(session: Session, org_id: str, message_id: uuid.UUID) -> str:
    """The address a contact is stored under. Raises NotFound for another org's message."""
    sender = session.scalar(select(Message.sender).where(Message.id == message_id, Message.org_id == org_id))
    if sender is None:
        raise NotFound("message not found")
    return sender.strip().lower()


def contact_of(session: Session, org_id: str, address: str, *, lock: bool = False) -> Contact | None:
    query = (
        select(Contact)
        .where(Contact.org_id == org_id, Contact.email == address)
        .execution_options(populate_existing=True)
    )
    return session.scalar(query.with_for_update() if lock else query)


def set_contact_pause(
    session: Session, *, org_id: str, message_id: uuid.UUID, paused: bool, actor: str, now: datetime
) -> bool:
    """Pause or resume the contact who sent this message. False: it was so already. Commits."""
    contact = contact_of(session, org_id, sender_of(session, org_id, message_id), lock=True)
    if contact is None or contact.paused == paused:
        session.rollback()
        if contact is None:
            raise NoContact("this sender is not a known contact")
        return False
    contact.paused = paused
    contact.paused_by, contact.paused_at = (actor, now) if paused else (None, None)
    contact.updated_at = now
    _record_contact(session, contact, "contact.pause" if paused else "contact.resume", actor)
    session.commit()
    return True


def opt_out(session: Session, *, org_id: str, message_id: uuid.UUID, actor: str, now: datetime) -> bool:
    """Opt the sender of this message out of every channel. A sender who is no contact becomes one,
    with the opt-out and no consent. Replies queued for them end here. Nothing in the app undoes it.
    False: they had opted out already. Commits."""
    address = sender_of(session, org_id, message_id)
    if not address:
        raise NoContact("this message has no sender address")
    contact = contact_of(session, org_id, address, lock=True)
    created = contact is None
    if contact is None:
        try:
            with session.begin_nested():
                contact = Contact(org_id=org_id, email=address, consents=[], revoked=[], opted_out=True)
                session.add(contact)
        except IntegrityError:  # an import or another reviewer added it first
            created, contact = False, contact_of(session, org_id, address, lock=True)
    if contact.opted_out and not created:
        session.rollback()
        return False
    contact.opted_out, contact.updated_at = True, now
    ended = _end_queued(session, org_id, address, actor)
    _record_contact(session, contact, "contact.opt_out", actor, new_contact=created, queued_ended=ended)
    session.commit()
    return True


def _end_queued(session: Session, org_id: str, address: str, actor: str) -> int:
    drafts = session.scalars(
        select(DraftRecord)
        .join(Message, Message.id == DraftRecord.message_id)
        .where(
            DraftRecord.org_id == org_id,
            Message.org_id == org_id,
            func.lower(func.trim(Message.sender)) == address,
            DraftRecord.send_request_id.is_not(None),
        )
        .order_by(DraftRecord.id)
        .execution_options(populate_existing=True)
    ).all()
    ended = 0
    for draft in drafts:
        request = stored_request(draft)
        if not clear_request(session, draft, request.id):  # cancelled meanwhile
            continue
        ended += 1
        record(
            session,
            actor=actor,
            action="send.request_void",
            entity=f"draft:{draft.id}",
            refs={
                "org_id": org_id,
                "draft_id": draft.id,
                "message_id": draft.message_id,
                "version": draft.version,
                **request_refs(request),
                **reason_refs(OPTED_OUT),
            },
        )
    return ended


def _record_contact(session: Session, contact: Contact, action: str, actor: str, **refs: int) -> None:
    session.flush()
    record(
        session,
        actor=actor,
        action=action,
        entity=f"contact:{contact.id}",
        refs={"org_id": contact.org_id, "contact_id": contact.id, **refs},
    )
