"""Notices to our own members: who wants which, and the outbox they leave through (task 2.15, ADR 0045).

`queue_invoice_notices` adds rows to the transaction of the Stripe event; `queue_digests` is the
worker's, once per member and day. A worker then claims a row, commits, checks everything again and
makes the email, and sends it with no transaction open. A row holds no address and no text. Every
write names the row's version, so of two workers one wins. Audit rows hold ids, codes and counts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Member, Notice, NoticeSetting
from app.db.org import bind_user
from app.domain.notices import (
    INVOICE_EXPIRES_AFTER,
    LEASE,
    MAX_ATTEMPTS,
    CancelReason,
    Email,
    NoticeError,
    NoticeKind,
    NoticeResult,
    NoticeState,
    NoticeType,
    digest_key,
    invoice_key,
    is_address,
    may_have,
    next_day,
    render,
    retry_at,
)
from app.services.digest import digest_counts
from app.services.orgs import membership
from app.services.review import utc

ACTOR = "system:notices"


class Refused(Exception):
    """Why a notice cannot be turned on. Safe to show."""


@dataclass(frozen=True)
class Claim:
    notice_id: uuid.UUID
    org_id: str
    user_id: uuid.UUID
    type: NoticeType
    attempt: int
    expires_at: datetime
    version: int  # after the claim


# --- a member's own setting -----------------------------------------------------------------------


def setting_of(session: Session, org_id: str, user_id: uuid.UUID) -> NoticeSetting | None:
    return session.scalar(
        select(NoticeSetting)
        .where(NoticeSetting.org_id == org_id, NoticeSetting.user_id == user_id)
        .execution_options(populate_existing=True)
    )


def _insert(session: Session, model, **values) -> bool:
    """Add a row unless its unique key is there already."""
    dialect = postgresql if session.get_bind().dialect.name == "postgresql" else sqlite
    statement = dialect.insert(model).values(**values).on_conflict_do_nothing()
    # Not `rowcount`, which is not set for such an insert on Postgres.
    return session.scalar(statement.returning(model.org_id)) is not None


def set_notice(
    session: Session, *, member: Member, kind: NoticeKind, on: bool, address: str | None, now: datetime
) -> None:
    """Turn one notice of `member` on or off. `address` is the one in their verified sign-in; it is
    kept only while a notice is on. Asking for what is already so changes nothing. Commits."""
    org_id, user_id, role = member.org_id, member.user_id, member.role
    if on and not may_have(kind, role):
        raise Refused("only an owner gets invoice notices")
    if on and not is_address(address):
        raise Refused("your sign-in has no email address")
    if not on and setting_of(session, org_id, user_id) is None:
        session.rollback()
        return
    _insert(
        session, NoticeSetting, user_id=user_id, org_id=org_id, invoice=False, digest=False, updated_at=now
    )
    row = session.scalar(
        select(NoticeSetting)
        .where(NoticeSetting.org_id == org_id, NoticeSetting.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    wanted = {"invoice": row.invoice, "digest": row.digest, kind.value: on}
    changed = wanted != {"invoice": row.invoice, "digest": row.digest}
    new_address = (address if on else row.email) if any(wanted.values()) else None
    moved = None not in (row.email, new_address) and new_address != row.email
    if changed or moved:
        row.invoice, row.digest = wanted["invoice"], wanted["digest"]
        row.email, row.updated_at = new_address, now
        record(
            session,
            actor=f"reviewer:{user_id}",
            action="notice.setting",
            entity=f"member:{user_id}",
            refs={"org_id": org_id, "kind": kind.value, "on": on, "address_changed": moved},
        )
    session.commit()


# --- the outbox -----------------------------------------------------------------------------------


def _queue(
    session: Session, org_id: str, user_id: uuid.UUID, notice: NoticeType, key: str, expires_at: datetime, now
) -> bool:
    notice_id = uuid.uuid4()
    added = _insert(
        session,
        Notice,
        id=notice_id,
        org_id=org_id,
        user_id=user_id,
        type=notice.value,
        dedupe_key=key,
        state=NoticeState.PENDING.value,
        attempts=0,
        next_attempt_at=now,
        expires_at=expires_at,
        version=1,
        created_at=now,
    )
    if added:
        refs = {"org_id": org_id, "user_id": user_id, "type": notice.value}
        record(session, actor=ACTOR, action="notice.queued", entity=f"notice:{notice_id}", refs=refs)
    return added


def _member(session: Session, org_id: str, user_id: uuid.UUID) -> Member | None:
    """The member as the database has it now: it shows a membership only to its own user."""
    bind_user(session, user_id)
    member = membership(session, user_id)
    return member if member is not None and member.org_id == org_id else None


def queue_invoice_notices(
    session: Session, *, org_id: str, notice: NoticeType, invoice_id: str, attempt: int, now: datetime
) -> int:
    """One row for each owner who turned it on, in the caller's transaction."""
    wanted = select(NoticeSetting.user_id).where(NoticeSetting.org_id == org_id, NoticeSetting.invoice)
    owners = [
        user_id
        for user_id in session.scalars(wanted.order_by(NoticeSetting.user_id)).all()
        if (member := _member(session, org_id, user_id)) is not None
        and may_have(NoticeKind.INVOICE, member.role)
    ]
    key = invoice_key(notice, invoice_id, attempt)
    return sum(
        _queue(session, org_id, user_id, notice, key, now + INVOICE_EXPIRES_AFTER, now) for user_id in owners
    )


def queue_digests(session: Session, org_id: str, day: date, now: datetime) -> int:
    """The day's digest for each member who wants it and has no row for that day yet. Whether there
    is anything to report is decided right before it is sent. Commits."""
    key = digest_key(day)
    there = select(Notice.id).where(
        Notice.org_id == org_id, Notice.user_id == NoticeSetting.user_id, Notice.dedupe_key == key
    )
    wanted = select(NoticeSetting.user_id).where(
        NoticeSetting.org_id == org_id, NoticeSetting.digest, ~there.exists()
    )
    users = session.scalars(wanted.order_by(NoticeSetting.user_id)).all()
    added = sum(
        _queue(session, org_id, user_id, NoticeType.DIGEST, key, next_day(now), now) for user_id in users
    )
    session.commit()
    return added


def sent_today(session: Session, org_id: str, now: datetime) -> int:
    """This org's emails of the UTC day. Other orgs are not seen here: Resend's own count is."""
    done = (NoticeState.SENT.value, NoticeState.UNKNOWN.value)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    query = select(func.count()).select_from(Notice)
    return session.scalar(
        query.where(Notice.org_id == org_id, Notice.state.in_(done), Notice.last_attempt_at >= midnight)
    )


def _write(session: Session, notice_id: uuid.UUID, org_id: str, version: int, **values) -> bool:
    """Change the row if it is still at `version`. The caller commits or rolls back."""
    statement = (
        update(Notice)
        .where(Notice.id == notice_id, Notice.org_id == org_id, Notice.version == version)
        .values(version=version + 1, **values)
        .execution_options(synchronize_session=False)
    )
    return session.execute(statement).rowcount == 1


def _record(session: Session, action: str, claim: Claim, *, latency_ms: int | None = None, **refs) -> None:
    record(
        session,
        actor=ACTOR,
        action=action,
        entity=f"notice:{claim.notice_id}",
        refs={"org_id": claim.org_id, "user_id": claim.user_id, "type": claim.type.value, **refs},
        latency_ms=latency_ms,
    )


def claim_next(session: Session, org_id: str, now: datetime) -> Claim | None:
    """Claim the notice that has been due longest, or one whose worker is gone. Commits."""
    due = or_(
        and_(Notice.state == NoticeState.PENDING.value, Notice.next_attempt_at <= now),
        and_(Notice.state == NoticeState.SENDING.value, Notice.claimed_at <= now - LEASE),
    )
    query = (
        select(Notice)
        .where(Notice.org_id == org_id, due)
        .order_by(Notice.next_attempt_at, Notice.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    while (row := session.scalar(query)) is not None:
        lost = row.claimed_at  # set only on a claim that a crash left
        claim = Claim(
            notice_id=row.id,
            org_id=org_id,
            user_id=row.user_id,
            type=NoticeType(row.type),
            attempt=row.attempts + 1,
            expires_at=utc(row.expires_at),
            version=row.version + 1,
        )
        over = lost is not None and row.attempts >= MAX_ATTEMPTS
        if over:  # a crash in the last attempt is a failed attempt like any other
            values = {"state": NoticeState.FAILED.value, "claimed_at": None}
        else:
            values = {"state": NoticeState.SENDING.value, "attempts": claim.attempt, "claimed_at": now}
        if lost is not None:
            values.update(last_attempt_at=lost, http_status=None, error_code=NoticeError.WORKER_STOPPED.value)
        if not _write(session, row.id, org_id, row.version, **values):
            session.rollback()  # another worker was first
            continue
        if lost is not None:
            _record(
                session,
                "notice.attempt",
                claim,
                attempt=row.attempts,
                outcome="failed" if over else "unknown",
                error_code=NoticeError.WORKER_STOPPED.value,
            )
        session.commit()
        if not over:
            return claim
    session.rollback()
    return None


def email_or_cancel(
    session: Session, claim: Claim, *, base_url: str, now: datetime
) -> tuple[str, Email] | None:
    """(the member's address, the email), from the database as it is now. None: it is not to be sent
    any more, and ends as cancelled. Ends the transaction either way."""
    why, address, email = _check(session, claim, base_url, now)
    if why is None:
        session.rollback()
        return address, email
    made = claim.attempt - 1  # this one sent nothing
    written = _write(
        session,
        claim.notice_id,
        claim.org_id,
        claim.version,
        state=NoticeState.CANCELLED.value,
        attempts=made,
        claimed_at=None,
    )
    if written:
        _record(session, "notice.cancelled", claim, attempts=made, cancel_reason=why.value)
        session.commit()
    else:
        session.rollback()
    return None


def _check(
    session: Session, claim: Claim, base_url: str, now: datetime
) -> tuple[CancelReason | None, str, Email | None]:
    if now >= claim.expires_at:
        return CancelReason.EXPIRED, "", None
    member = _member(session, claim.org_id, claim.user_id)
    if member is None:
        return CancelReason.NOT_A_MEMBER, "", None
    setting = setting_of(session, claim.org_id, claim.user_id)
    wanted = (
        setting is not None
        and {
            NoticeKind.INVOICE: setting.invoice,
            NoticeKind.DIGEST: setting.digest,
        }[claim.type.kind]
    )
    if not wanted or not setting.email:
        return CancelReason.TURNED_OFF, "", None
    if not may_have(claim.type.kind, member.role):
        return CancelReason.NOT_AN_OWNER, "", None
    counts = digest_counts(session, claim.org_id) if claim.type is NoticeType.DIGEST else None
    if counts is not None and counts.nothing:
        return CancelReason.NOTHING_TO_REPORT, "", None
    return None, setting.email, render(claim.type, base_url, counts)


def finish(
    session: Session, claim: Claim, result: NoticeResult, *, now: datetime, latency_ms: int
) -> str | None:
    """Store what an attempt gave. None: the claim had run out and belongs to another worker, which
    has already written this attempt down as unknown. Commits."""
    again = None
    if result.accepted:
        state, outcome = NoticeState.SENT, "sent"
    elif result.error is NoticeError.SENT_BEFORE:
        state, outcome = NoticeState.UNKNOWN, "unknown"
    elif again := retry_at(claim.attempt, now, result):
        state, outcome = NoticeState.PENDING, "will_retry"
    else:
        state, outcome = NoticeState.FAILED, "failed"
    error = result.error.value if result.error else None
    written = _write(
        session,
        claim.notice_id,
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
    what = {"http_status": result.http_status, "error_code": error}
    _record(
        session,
        "notice.attempt",
        claim,
        attempt=claim.attempt,
        outcome=outcome,
        latency_ms=latency_ms,
        **{key: value for key, value in what.items() if value is not None},
    )
    session.commit()
    return outcome
