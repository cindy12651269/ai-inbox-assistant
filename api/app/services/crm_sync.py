"""The outbox of approved drafts that the CRM is to hear of (task 2.13, ADR 0046).

`services.crm_queue` adds a row to the approval's transaction, so it exists exactly if the approval
does. A worker then claims a row, commits, reads what is to be sent and calls with no transaction open. Every
write names the row's version: of two workers, or a worker and an owner, one wins. The row and the
audit hold ids, codes and counts, never an address, a name, a title or the token.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact, CrmSync, DraftRecord, Message, Task
from app.domain.crm import (
    CONTACT,
    LEASE,
    RETRY_AFTER,
    CrmContact,
    CrmError,
    CrmProblem,
    CrmTask,
    Interaction,
    SkipReason,
    SyncState,
    address_problem,
    may_sync,
    retry_at,
)
from app.domain.tasks import TaskStatus
from app.services.review import Conflict, NotFound, utc

ACTOR = "system:crm"


@dataclass
class Claim:
    sync_id: uuid.UUID
    org_id: str
    draft_id: uuid.UUID
    attempt: int
    version: int  # of the row, after the last write under this claim
    steps: dict[str, str | None]  # step -> the CRM's id, or None: begun, and the outcome is not known

    @property
    def steps_done(self) -> int:
        return sum(1 for external_id in self.steps.values() if external_id is not None)


@dataclass(frozen=True)
class Work:
    contact: CrmContact
    interaction: Interaction
    tasks: list[tuple[uuid.UUID, CrmTask]]


def _write(session: Session, sync_id: uuid.UUID, org_id: str, version: int, **values) -> bool:
    """Change the row if it is still at `version`. The caller commits or rolls back."""
    return (
        session.execute(
            update(CrmSync)
            .where(CrmSync.id == sync_id, CrmSync.org_id == org_id, CrmSync.version == version)
            .values(version=version + 1, **values)
            .execution_options(synchronize_session=False)
        ).rowcount
        == 1
    )


def _record(
    session: Session, action: str, row: Claim | CrmSync, *, actor=ACTOR, latency_ms=None, **refs
) -> None:
    record(
        session,
        actor=actor,
        action=action,
        entity=f"draft:{row.draft_id}",
        refs={
            "org_id": row.org_id,
            "sync_id": row.sync_id if isinstance(row, Claim) else row.id,
            "draft_id": row.draft_id,
            **refs,
        },
        latency_ms=latency_ms,
    )


def claim_next(session: Session, org_id: str, now: datetime) -> Claim | None:
    """Claim the draft that has been due longest, or one whose worker is gone. Commits."""
    due = or_(
        and_(CrmSync.state == SyncState.PENDING.value, CrmSync.next_attempt_at <= now),
        and_(CrmSync.state == SyncState.SYNCING.value, CrmSync.claimed_at <= now - LEASE),
    )
    query = (
        select(CrmSync)
        .where(CrmSync.org_id == org_id, due)
        .order_by(CrmSync.next_attempt_at, CrmSync.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    while (row := session.scalar(query)) is not None:
        lost = row.claimed_at  # set only on a claim that a crash left
        values = {"state": SyncState.SYNCING.value, "attempts": row.attempts + 1, "claimed_at": now}
        if lost is not None:
            values.update(last_attempt_at=lost, http_status=None, error_code=CrmProblem.WORKER_STOPPED.value)
        if not _write(session, row.id, org_id, row.version, **values):
            session.rollback()  # another worker was first
            continue
        if lost is not None:
            _record(
                session,
                "crm.attempt",
                row,
                attempt=row.attempts,
                outcome="unknown",
                error_code=CrmProblem.WORKER_STOPPED.value,
            )
        claim = Claim(
            sync_id=row.id,
            org_id=org_id,
            draft_id=row.draft_id,
            attempt=row.attempts + 1,
            version=row.version + 1,
            steps=dict(row.steps),
        )
        session.commit()
        return claim
    session.rollback()
    return None


def work_or_skip(session: Session, claim: Claim, *, link_base: str | None) -> Work | None:
    """What is to be sent, as it is now. None: there is nobody to sync, and the row ends as skipped.
    Ends the transaction either way."""
    draft, message = session.execute(
        select(DraftRecord, Message)
        .join(Message, and_(Message.id == DraftRecord.message_id, Message.org_id == DraftRecord.org_id))
        .where(DraftRecord.id == claim.draft_id, DraftRecord.org_id == claim.org_id)
    ).one()
    reason = address_problem(message.sender)
    if not may_sync(draft.status) or draft.approved_at is None:
        reason = SkipReason.NOT_APPROVED
    if reason is not None:
        session.rollback()
        _skip(session, claim, reason)
        return None
    email = message.sender.strip().lower()
    name = session.scalar(select(Contact.name).where(Contact.org_id == claim.org_id, Contact.email == email))
    tasks = session.scalars(
        select(Task)
        .where(
            Task.org_id == claim.org_id, Task.message_id == message.id, Task.status == TaskStatus.OPEN.value
        )
        .order_by(Task.created_at, Task.id)
    ).all()
    at = utc(draft.approved_at)
    work = Work(
        contact=CrmContact(email=email, name=name),
        interaction=Interaction(
            reference=claim.sync_id.hex,
            at=at,
            channel=message.source,
            category=draft.category,
            urgency=draft.urgency,
            link=f"{link_base.rstrip('/')}/drafts/{draft.id}" if link_base else None,
        ),
        tasks=[(t.id, CrmTask(reference=t.id.hex, at=at, title=t.title, urgency=t.urgency)) for t in tasks],
    )
    session.rollback()
    return work


def _skip(session: Session, claim: Claim, reason: SkipReason) -> None:
    made = claim.attempt - 1  # this one called nobody
    if _write(
        session,
        claim.sync_id,
        claim.org_id,
        claim.version,
        state=SyncState.SKIPPED.value,
        attempts=made,
        claimed_at=None,
        error_code=reason.value,
    ):
        _record(session, "crm.skipped", claim, attempts=made, error_code=reason.value)
        session.commit()
    else:
        session.rollback()


def save_step(session: Session, claim: Claim, step: str, external_id: str | None) -> bool:
    """Keep what a step gave, or with None that it begins now. False: the claim belongs to another
    worker. Commits."""
    steps = {**claim.steps, step: external_id}
    if not _write(session, claim.sync_id, claim.org_id, claim.version, steps=steps):
        session.rollback()
        return False
    session.commit()
    claim.steps, claim.version = steps, claim.version + 1
    return True


def hand_back(session: Session, claim: Claim, *, now: datetime, latency_ms: int) -> None:
    """The time for one turn is up and steps are left: go on in the next. Not a failed attempt. Commits."""
    if _write(
        session,
        claim.sync_id,
        claim.org_id,
        claim.version,
        state=SyncState.PENDING.value,
        attempts=claim.attempt - 1,
        claimed_at=None,
        next_attempt_at=now,
    ):
        _record(
            session,
            "crm.attempt",
            claim,
            attempt=claim.attempt,
            outcome="continued",
            steps_done=claim.steps_done,
            latency_ms=latency_ms,
        )
        session.commit()
    else:
        session.rollback()


def finish(
    session: Session, claim: Claim, error: CrmError | None, *, now: datetime, latency_ms: int
) -> str | None:
    """Store how an attempt ended. None: the claim had run out and belongs to another worker. Commits."""
    again = retry_at(claim.attempt, now, error.retry_after) if error else None
    if error is None:
        state, outcome = SyncState.SYNCED, "synced"
    elif again is not None:
        state, outcome = SyncState.PENDING, "will_retry"
    else:
        state, outcome = SyncState.FAILED, "failed"
    status = error.http_status if error else None
    problem = error.problem.value if error and error.problem else None
    written = _write(
        session,
        claim.sync_id,
        claim.org_id,
        claim.version,
        state=state.value,
        claimed_at=None,
        last_attempt_at=now,
        http_status=status,
        error_code=problem,
        **({"next_attempt_at": again} if again else {}),
    )
    if not written:
        session.rollback()
        return None
    what = {"http_status": status, "error_code": problem}
    _record(
        session,
        "crm.attempt",
        claim,
        attempt=claim.attempt,
        outcome=outcome,
        steps_done=claim.steps_done,
        latency_ms=latency_ms,
        **{k: v for k, v in what.items() if v is not None},
    )
    if state is SyncState.FAILED:
        _record(session, "crm.failed", claim, attempts=claim.attempt, steps_done=claim.steps_done)
    session.commit()
    return outcome


def of_draft(session: Session, org_id: str, draft_id: uuid.UUID) -> CrmSync | None:
    """The draft's row, as the database has it now."""
    return session.scalar(
        select(CrmSync)
        .where(CrmSync.org_id == org_id, CrmSync.draft_id == draft_id)
        .execution_options(populate_existing=True)
    )


def try_again(
    session: Session,
    *,
    org_id: str,
    draft_id: uuid.UUID,
    expected_version: int,
    actor: str,
    now: datetime,
) -> None:
    """Put a failed sync back in the queue, with a new round of attempts. Finished steps stay finished,
    but the contact is matched again: it may have been deleted or merged in the CRM. The caller has
    checked that `actor` is an owner. Commits."""
    row = of_draft(session, org_id, draft_id)
    if row is None:
        raise NotFound("no such sync")
    if row.version != expected_version:
        raise Conflict("the CRM sync changed meanwhile")
    if row.state != SyncState.FAILED:
        raise Conflict("only a failed CRM sync can be tried again")
    # Not sooner than a first retry: what the last attempt made must be in the CRM's search by then.
    earliest = (utc(row.last_attempt_at) or now - timedelta(days=1)) + RETRY_AFTER[0]
    made = row.attempts
    if not _write(
        session,
        row.id,
        org_id,
        expected_version,
        state=SyncState.PENDING.value,
        attempts=0,
        next_attempt_at=max(now, earliest),
        steps={step: external_id for step, external_id in row.steps.items() if step != CONTACT},
    ):
        session.rollback()
        raise Conflict("the CRM sync changed meanwhile")
    _record(session, "crm.requeued", row, actor=actor, attempts=made)
    session.commit()


def seen_at(row: CrmSync) -> tuple[datetime | None, datetime | None]:
    """(last attempt, next attempt). There is a next one only while it waits."""
    waiting = row.state == SyncState.PENDING
    return utc(row.last_attempt_at), utc(row.next_attempt_at) if waiting else None
