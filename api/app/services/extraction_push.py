"""The outbox of extractions that go to the customer's webhook (task 2.10, ADR 0042).

`queue_push` adds a row to the caller's transaction, so it exists exactly if the extraction's new
status does. A worker then claims a row, commits, reads the extraction again and sends it with no
transaction open. Every write names the row's version: of two workers, or a worker and an owner,
one wins. Audit rows hold ids, codes and counts, never a field value, the address or the secret.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Extraction, ExtractionDelivery
from app.domain.extraction_push import (
    LEASE,
    DeliveryState,
    PushError,
    PushResult,
    event_body,
    is_pushed,
    retry_at,
)
from app.services.review import Conflict, NotFound, utc

ACTOR = "system:webhook"


@dataclass(frozen=True)
class Claim:
    delivery_id: uuid.UUID
    org_id: str
    extraction_id: uuid.UUID
    extraction_version: int
    extraction_status: str
    attempt: int
    version: int  # of the delivery, after the claim


def queue_push(
    session: Session, *, org_id: str, extraction_id: uuid.UUID, version: int, status: str, now: datetime
) -> bool:
    """Queue this version of the extraction, in the caller's transaction. False: not one to push."""
    if not is_pushed(status):
        return False
    session.add(
        ExtractionDelivery(
            org_id=org_id,
            extraction_id=extraction_id,
            extraction_version=version,
            extraction_status=str(status),
            state=DeliveryState.PENDING.value,
            attempts=0,
            next_attempt_at=now,
            version=1,
            created_at=now,
        )
    )
    session.flush()
    return True


def _write(session: Session, delivery_id: uuid.UUID, org_id: str, version: int, **values) -> bool:
    """Change the row if it is still at `version`. The caller commits or rolls back."""
    return (
        session.execute(
            update(ExtractionDelivery)
            .where(
                ExtractionDelivery.id == delivery_id,
                ExtractionDelivery.org_id == org_id,
                ExtractionDelivery.version == version,
            )
            .values(version=version + 1, **values)
            .execution_options(synchronize_session=False)
        ).rowcount
        == 1
    )


def _record(
    session: Session, action: str, row: Claim | ExtractionDelivery, *, actor=ACTOR, latency_ms=None, **refs
) -> None:
    record(
        session,
        actor=actor,
        action=action,
        entity=f"extraction:{row.extraction_id}",
        refs={
            "org_id": row.org_id,
            "delivery_id": row.delivery_id if isinstance(row, Claim) else row.id,
            "extraction_version": row.extraction_version,
            **refs,
        },
        latency_ms=latency_ms,
    )


def claim_next(session: Session, org_id: str, now: datetime) -> Claim | None:
    """Claim the delivery that has been due longest, or one whose worker is gone. Commits."""
    due = or_(
        and_(
            ExtractionDelivery.state == DeliveryState.PENDING.value,
            ExtractionDelivery.next_attempt_at <= now,
        ),
        and_(
            ExtractionDelivery.state == DeliveryState.SENDING.value,
            ExtractionDelivery.claimed_at <= now - LEASE,
        ),
    )
    query = (
        select(ExtractionDelivery)
        .where(ExtractionDelivery.org_id == org_id, due)
        .order_by(ExtractionDelivery.next_attempt_at, ExtractionDelivery.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    while (row := session.scalar(query)) is not None:
        lost = row.claimed_at  # set only on a claim that a crash left
        values = {"state": DeliveryState.SENDING.value, "attempts": row.attempts + 1, "claimed_at": now}
        if lost is not None:
            values.update(last_attempt_at=lost, http_status=None, error_code=PushError.WORKER_STOPPED.value)
        if not _write(session, row.id, org_id, row.version, **values):
            session.rollback()  # another worker was first
            continue
        if lost is not None:
            _record(
                session,
                "push.attempt",
                row,
                attempt=row.attempts,
                outcome="unknown",
                error_code=PushError.WORKER_STOPPED.value,
            )
        claim = Claim(
            delivery_id=row.id,
            org_id=org_id,
            extraction_id=row.extraction_id,
            extraction_version=row.extraction_version,
            extraction_status=row.extraction_status,
            attempt=row.attempts + 1,
            version=row.version + 1,
        )
        session.commit()
        return claim
    session.rollback()
    return None


def body_or_cancel(session: Session, claim: Claim) -> bytes | None:
    """The request body, from the extraction as it is now. None: it changed since it was queued, and
    the delivery ends as cancelled. Ends the transaction either way."""
    row = session.execute(
        select(Extraction.version, Extraction.status, Extraction.doc_type, Extraction.fields).where(
            Extraction.id == claim.extraction_id, Extraction.org_id == claim.org_id
        )
    ).one_or_none()
    if row is not None and (row.version, row.status) == (claim.extraction_version, claim.extraction_status):
        session.rollback()
        return event_body(
            event_id=claim.delivery_id,
            extraction_id=claim.extraction_id,
            version=row.version,
            status=row.status,
            doc_type=row.doc_type,
            fields=row.fields,
        )
    made = claim.attempt - 1  # this one sent nothing
    if _write(
        session,
        claim.delivery_id,
        claim.org_id,
        claim.version,
        state=DeliveryState.CANCELLED.value,
        attempts=made,
        claimed_at=None,
    ):
        _record(session, "push.cancelled", claim, attempts=made)
        session.commit()
    else:
        session.rollback()
    return None


def finish(
    session: Session, claim: Claim, result: PushResult, *, now: datetime, latency_ms: int
) -> str | None:
    """Store what an attempt gave. None: the claim had run out and belongs to another worker, which
    has already written this attempt down as unknown. Commits."""
    again = None if result.delivered else retry_at(claim.attempt, now)
    if result.delivered:
        state, outcome = DeliveryState.DELIVERED, "delivered"
    elif again is not None:
        state, outcome = DeliveryState.PENDING, "will_retry"
    else:
        state, outcome = DeliveryState.FAILED, "failed"
    error = result.error.value if result.error else None
    written = _write(
        session,
        claim.delivery_id,
        claim.org_id,
        claim.version,
        state=state.value,
        claimed_at=None,
        last_attempt_at=now,
        http_status=result.http_status,
        error_code=error,
        **({"next_attempt_at": again} if again else {}),
    )
    if not written:
        session.rollback()
        return None
    what = {"http_status": result.http_status} if error is None else {"error_code": error}
    _record(
        session, "push.attempt", claim, attempt=claim.attempt, outcome=outcome, latency_ms=latency_ms, **what
    )
    if state is DeliveryState.FAILED:
        _record(session, "push.failed", claim, attempts=claim.attempt)
    session.commit()
    return outcome


def latest(session: Session, org_id: str, extraction_id: uuid.UUID) -> ExtractionDelivery | None:
    """The delivery of the newest version that was queued, as the database has it now."""
    return session.scalar(
        select(ExtractionDelivery)
        .where(ExtractionDelivery.org_id == org_id, ExtractionDelivery.extraction_id == extraction_id)
        .order_by(ExtractionDelivery.extraction_version.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


def can_send_again(delivery: ExtractionDelivery, extraction: Extraction) -> bool:
    return delivery.state == DeliveryState.FAILED and (
        (extraction.version, extraction.status) == (delivery.extraction_version, delivery.extraction_status)
    )


def send_again(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    delivery_id: uuid.UUID,
    expected_version: int,
    actor: str,
    now: datetime,
) -> None:
    """Put a failed delivery back in the queue, with a new round of attempts and the same event id.
    The caller has checked that `actor` is an owner. Commits."""
    extraction = session.scalar(
        select(Extraction)
        .where(Extraction.id == extraction_id, Extraction.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    delivery = latest(session, org_id, extraction_id) if extraction is not None else None
    if delivery is None:
        raise NotFound("no such delivery")
    if (delivery.id, delivery.version) != (delivery_id, expected_version):
        raise Conflict("the delivery changed meanwhile")
    if not can_send_again(delivery, extraction):
        raise Conflict("only a failed delivery of the current version can be sent again")
    made = delivery.attempts
    if not _write(
        session,
        delivery_id,
        org_id,
        expected_version,
        state=DeliveryState.PENDING.value,
        attempts=0,
        next_attempt_at=now,
    ):
        session.rollback()
        raise Conflict("the delivery changed meanwhile")
    _record(session, "push.requeued", delivery, actor=actor, attempts=made)
    session.commit()


def seen_at(delivery: ExtractionDelivery) -> tuple[datetime | None, datetime | None]:
    """(last attempt, next attempt). There is a next one only while it waits."""
    waiting = delivery.state == DeliveryState.PENDING
    return utc(delivery.last_attempt_at), utc(delivery.next_attempt_at) if waiting else None
