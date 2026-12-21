"""Fill `messages.rfc_message_id` for messages stored before migration 0004 (follow-up #66).

Without it a reply threads by `threadId` only. Only a NULL is ever filled: a stored value is never
overwritten, so a rerun changes nothing. Org-scoped. The ids come from the synthetic demo fixtures,
matched on `provider_id` (the demo mailbox is the fake provider).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message
from app.domain.ids import is_valid_org_id
from app.domain.mail import InboundMessage
from app.services.ingest import _message_id_header

ACTOR = "backfill_rfc_ids"


@dataclass(frozen=True)
class BackfillResult:
    updated: int
    skipped: int  # already had a value, not in this org, or the id did not fit


def backfill_rfc_message_ids(
    session: Session, *, org_id: str, provider: str, messages: list[InboundMessage]
) -> BackfillResult:
    """Set `rfc_message_id` from `messages` where it is NULL. Commits. Audit holds counts only."""
    if not is_valid_org_id(org_id):
        raise ValueError("invalid org id")
    updated = skipped = 0
    for m in messages:
        value = _message_id_header(m.rfc_message_id)
        if value is None:
            skipped += 1
            continue
        result = session.execute(
            update(Message)
            .where(
                Message.org_id == org_id,
                Message.provider == provider,
                Message.provider_id == m.provider_id,
                Message.rfc_message_id.is_(None),
            )
            .values(rfc_message_id=value)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount:
            updated += result.rowcount
        else:
            skipped += 1
    record(
        session,
        actor=ACTOR,
        action="backfill.rfc_message_id",
        entity=f"org:{org_id}",
        refs={"org_id": org_id, "updated": updated, "skipped": skipped},
    )
    session.commit()
    return BackfillResult(updated, skipped)
