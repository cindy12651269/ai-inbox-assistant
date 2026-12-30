"""Contact memory: create, list, change and delete (task 1.8, ADR 0020).

Every function takes the org and filters on it: a memory of another org is "not found", never
"forbidden". Changes are optimistic: `update` and `delete` need the version the caller last saw and
raise `VersionConflict` if it moved. Audit rows hold ids, the source, lengths and field names. They
never hold the text or an address. The functions flush but do not commit.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact, ContactMemory, Message
from app.domain.memory import MemoryRefused, MemorySource, clean_text, contact_key, may_remember


class VersionConflict(RuntimeError):
    """The memory changed since the caller read it."""


def _audit(session: Session, action: str, memory: ContactMemory, actor: str, **extra) -> None:
    record(
        session,
        actor=actor,
        action=action,
        entity=f"memory:{memory.id}",
        refs={
            "org_id": memory.org_id,
            "memory_id": memory.id,
            "contact_key": memory.contact_key,
            "source": memory.source,
            **extra,
        },
    )


def _prepare(
    session: Session, org_id: str, message_id: uuid.UUID, text: str, source: MemorySource
) -> tuple[str, str]:
    """(sender, stored text) of a memory that is allowed, or the reason it is not. No writes."""
    found = session.execute(
        select(Message.sender, Message.source).where(Message.id == message_id, Message.org_id == org_id)
    ).one_or_none()
    if found is None:
        raise LookupError("message not found")
    sender, source_of_message = found
    if source_of_message != "email":
        # Anyone can type a customer's address into a form: nothing is filed under it (ADR 0032).
        raise MemoryRefused("the sender of this message is unverified: nothing is remembered from it")
    stored = clean_text(text)
    contact = session.scalar(
        select(Contact).where(Contact.org_id == org_id, Contact.email == sender.strip().lower())
    )
    if not may_remember(
        source,
        has_contact=contact is not None,
        consents=contact.consents if contact else (),
        opted_out=bool(contact and contact.opted_out),
    ):
        raise MemoryRefused("no recorded consent for this contact: only a manual memory is allowed")
    return sender, stored


def check_may_remember(
    session: Session, *, org_id: str, message_id: uuid.UUID, text: str, source: MemorySource
) -> None:
    """Raise what `create_memory` would raise, without writing: lets a caller refuse a request
    before it changes anything else."""
    _prepare(session, org_id, message_id, text, source)


def create_memory(
    session: Session,
    *,
    org_id: str,
    message_id: uuid.UUID,
    text: str,
    source: MemorySource,
    source_ref: uuid.UUID | None = None,
    actor: str,
) -> ContactMemory:
    """Remember something about the sender of one of this org's messages. The contact is found from
    the message, so no address is passed in or out. LookupError if the message is not this org's;
    MemoryRefused if the text is invalid or consent does not allow it."""
    sender, stored = _prepare(session, org_id, message_id, text, source)
    now = datetime.now(UTC)
    memory = ContactMemory(
        org_id=org_id,
        contact_key=contact_key(org_id, sender),
        text=stored,
        source=source.value,
        source_ref=source_ref or (message_id if source is MemorySource.MESSAGE else None),
        created_by=actor,
        created_at=now,
        updated_at=now,
    )
    session.add(memory)
    session.flush()
    _audit(session, "memory.create", memory, actor, text_length=len(stored))
    return memory


def list_memories(
    session: Session, org_id: str, *, contact: str | None = None, limit: int = 100
) -> list[ContactMemory]:
    query = select(ContactMemory).where(ContactMemory.org_id == org_id)
    if contact is not None:
        query = query.where(ContactMemory.contact_key == contact)
    order = (ContactMemory.updated_at.desc(), ContactMemory.created_at.desc(), ContactMemory.text)
    return list(session.scalars(query.order_by(*order).limit(limit)))


def _get(session: Session, org_id: str, memory_id: uuid.UUID) -> ContactMemory:
    memory = session.scalar(
        select(ContactMemory).where(ContactMemory.id == memory_id, ContactMemory.org_id == org_id)
    )
    if memory is None:
        raise LookupError("memory not found")
    return memory


def update_memory(
    session: Session, *, org_id: str, memory_id: uuid.UUID, expected_version: int, text: str, actor: str
) -> ContactMemory:
    """Change the text. LookupError if absent or another org's; VersionConflict if the version moved."""
    memory = _get(session, org_id, memory_id)
    stored = clean_text(text)
    old_length = len(memory.text)
    won = session.execute(
        update(ContactMemory)
        .where(
            ContactMemory.id == memory_id,
            ContactMemory.org_id == org_id,
            ContactMemory.version == expected_version,
        )
        .values(text=stored, updated_at=datetime.now(UTC), version=ContactMemory.version + 1)
    ).rowcount
    if won != 1:
        raise VersionConflict("the memory changed since it was read")
    session.refresh(memory)
    _audit(
        session,
        "memory.update",
        memory,
        actor,
        changed=["text"],
        old_length=old_length,
        new_length=len(stored),
        version=memory.version,
    )
    return memory


def delete_memory(
    session: Session, *, org_id: str, memory_id: uuid.UUID, expected_version: int, actor: str
) -> None:
    """Delete the row. It can never be recalled again; the audit row keeps its id and source only."""
    memory = _get(session, org_id, memory_id)
    won = session.execute(
        delete(ContactMemory).where(
            ContactMemory.id == memory_id,
            ContactMemory.org_id == org_id,
            ContactMemory.version == expected_version,
        )
    ).rowcount
    if won != 1:
        raise VersionConflict("the memory changed since it was read")
    session.expunge(memory)
    _audit(session, "memory.delete", memory, actor, version=expected_version)
