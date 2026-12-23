"""Contact memory for the triage flow: the stored memories of the sender (task 1.8, ADR 0020)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import ContactMemory
from app.db.org import bind_org
from app.domain.memory import contact_key
from app.retrieval.base import MemoryItem


class PgContactMemory:
    """The k most recently changed memories of this org about this sender. Recency, not meaning
    (ADR 0020). A deleted memory is a deleted row, so it cannot come back."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def recall(self, org_id: str, contact: str, k: int) -> list[MemoryItem]:
        key = contact_key(org_id, contact)
        order = (ContactMemory.updated_at.desc(), ContactMemory.created_at.desc(), ContactMemory.text)
        with self._sessions() as session:
            bind_org(session, org_id)
            rows = session.scalars(
                select(ContactMemory)
                .where(ContactMemory.org_id == org_id, ContactMemory.contact_key == key)
                .order_by(*order)
                .limit(k)
            )
            return [MemoryItem(str(r.id), r.text, r.source) for r in rows]
