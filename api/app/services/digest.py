"""The four numbers of a member's daily digest (task 2.15, ADR 0047).

Kept apart from the rest of the notices: this is the only part of them that may look at drafts,
extractions and tasks, and it returns counts and nothing else.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import DraftRecord, Extraction, Task
from app.domain.drafts import DraftStatus
from app.domain.extraction import ExtractionStatus
from app.domain.notices import DigestCounts
from app.domain.tasks import TaskStatus

NOT_SENT = (DraftStatus.SEND_FAILED.value, DraftStatus.SEND_UNKNOWN.value)


def digest_counts(session: Session, org_id: str) -> DigestCounts:
    def count(model, *statuses: str) -> int:
        query = select(func.count()).select_from(model)
        return session.scalar(query.where(model.org_id == org_id, model.status.in_(statuses)))

    return DigestCounts(
        drafts=count(DraftRecord, DraftStatus.PENDING.value),
        extractions=count(Extraction, ExtractionStatus.NEEDS_REVIEW.value),
        tasks=count(Task, TaskStatus.OPEN.value),
        failed_sends=count(DraftRecord, *NOT_SENT),
    )
