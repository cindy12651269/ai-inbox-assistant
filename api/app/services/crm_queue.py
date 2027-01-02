"""Queue an approved draft for the CRM (task 2.13, ADR 0046). Apart from `services.crm_sync`, which
imports from the review service that calls this."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.db.models import CrmSync
from app.domain.crm import SyncState


def queue_sync(session: Session, *, org_id: str, draft_id: uuid.UUID, now: datetime) -> None:
    """Queue the draft, in the caller's transaction. The unique key allows one row per draft."""
    session.add(
        CrmSync(
            org_id=org_id,
            draft_id=draft_id,
            state=SyncState.PENDING.value,
            steps={},
            attempts=0,
            next_attempt_at=now,
            version=1,
            created_at=now,
        )
    )
    session.flush()
