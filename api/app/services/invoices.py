"""Invoices on their way to the accounting program (task 2.14, ADR 0048).

A person confirms one (`confirm`), and nothing else makes a row. A worker then claims it, commits, and
calls the accounting program with no transaction open. Each step that changed something there is
stored before the next, so a crash goes on where it stopped. Every write names the row's version: of
two workers, or a worker and an owner, one wins. Audit rows hold our own ids, codes and counts, never
a confirmed value or an id of the accounting program.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Extraction, Invoice
from app.domain.accounting import AccountingProblem, NewInvoice, Receipt, SyncError, Then
from app.domain.invoices import (
    LEASE,
    MAX_ATTEMPTS,
    InvoiceState,
    NotInvoiceable,
    Offer,
    customer_name,
    offer,
    retry_at,
)
from app.services.review import Conflict, InvalidInput, NotFound, utc

ACTOR = "system:accounting"


@dataclass(frozen=True)
class Claim:
    org_id: str
    extraction_id: uuid.UUID
    extraction_version: int
    extraction_status: str
    invoice: NewInvoice
    customer_id: str | None
    create_started_at: datetime | None
    attempt: int
    version: int  # of the row, after the last write of this claim


def _write(session: Session, invoice_id: uuid.UUID, org_id: str, version: int, **values: Any) -> bool:
    """Change the row if it is still at `version`. The caller commits or rolls back."""
    return (
        session.execute(
            update(Invoice)
            .where(Invoice.id == invoice_id, Invoice.org_id == org_id, Invoice.version == version)
            .values(version=version + 1, **values)
            .execution_options(synchronize_session=False)
        ).rowcount
        == 1
    )


def _record(
    session: Session, action: str, row: Claim | Invoice, *, actor: str = ACTOR, latency_ms=None, **refs
) -> None:
    record(
        session,
        actor=actor,
        action=action,
        entity=f"extraction:{row.extraction_id}",
        refs={
            "org_id": row.org_id,
            "invoice_id": row.invoice.id if isinstance(row, Claim) else row.id,
            "extraction_version": row.extraction_version,
            **refs,
        },
        latency_ms=latency_ms,
    )


# --- a person's decisions -------------------------------------------------------------------------


def offer_for(extraction: Extraction) -> Offer | NotInvoiceable:
    return offer(extraction.status, extraction.doc_type, extraction.fields)


def latest(session: Session, org_id: str, extraction_id: uuid.UUID) -> Invoice | None:
    """The extraction's invoice, as the database has it now."""
    return session.scalar(
        select(Invoice)
        .where(Invoice.org_id == org_id, Invoice.extraction_id == extraction_id)
        .execution_options(populate_existing=True)
    )


def _is_current(invoice: Invoice, extraction: Extraction) -> bool:
    return (extraction.version, extraction.status) == (invoice.extraction_version, invoice.extraction_status)


def can_confirm(invoice: Invoice | None, extraction: Extraction) -> bool:
    """A cancelled one, or a failed one of an older version, is confirmed again in the same row."""
    if isinstance(offer_for(extraction), NotInvoiceable):
        return False
    if invoice is None or invoice.state == InvoiceState.CANCELLED:
        return True
    return invoice.state == InvoiceState.FAILED and not _is_current(invoice, extraction)


def can_try_again(invoice: Invoice, extraction: Extraction) -> bool:
    return invoice.state == InvoiceState.FAILED and _is_current(invoice, extraction)


def fixed_name(invoice: Invoice | None) -> str | None:
    """Once the invoice's create was begun, it may exist under this customer, and is looked for there."""
    return invoice.customer_name if invoice is not None and invoice.create_started_at else None


def _usable_name(value: str, invoice: Invoice | None) -> str:
    try:
        name = customer_name(value)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from None
    if fixed_name(invoice) not in (None, name):
        raise Conflict("the customer can no longer be changed: an invoice for it may exist already")
    return name


def _load(session: Session, org_id: str, extraction_id: uuid.UUID) -> Extraction:
    extraction = session.scalar(
        select(Extraction)
        .where(Extraction.id == extraction_id, Extraction.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    if extraction is None:
        raise NotFound("extraction not found")
    return extraction


def _insert(session: Session, **values: Any) -> bool:
    """Add the row unless the extraction has one already."""
    dialect = postgresql if session.get_bind().dialect.name == "postgresql" else sqlite
    statement = dialect.insert(Invoice).values(**values).on_conflict_do_nothing()
    return session.scalar(statement.returning(Invoice.id)) is not None


def confirm(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    expected_version: int,
    customer: str,
    actor: str,
    now: datetime,
) -> None:
    """Queue the invoice with the values of the extraction's `expected_version`, as the person saw
    them, and the customer's name. Commits."""
    extraction = _load(session, org_id, extraction_id)
    if extraction.version != expected_version:
        raise Conflict("the extraction changed meanwhile")
    offered, row = offer_for(extraction), latest(session, org_id, extraction_id)
    if isinstance(offered, NotInvoiceable):
        raise Conflict(f"this extraction cannot become an invoice: {offered.value}")
    if not can_confirm(row, extraction):
        raise Conflict("this extraction has an invoice already")
    name = _usable_name(customer, row)
    values = {
        "extraction_version": extraction.version,
        "extraction_status": extraction.status,
        "confirmed_by": actor,
        "customer_name": name,
        "number": offered.number,
        "issue_date": offered.issue_date,
        "due_date": offered.due_date,
        "total": offered.total,
        "currency": offered.currency,
        "state": InvoiceState.PENDING.value,
        "attempts": 0,
        "next_attempt_at": now,
        "last_attempt_at": None,
        "http_status": None,
        "error_code": None,
    }
    if row is None:
        ours = uuid.uuid4()
        ids = {"id": ours, "org_id": org_id, "extraction_id": extraction_id}
        written = _insert(session, **ids, **values, request_round=0, version=1, created_at=now)
    else:
        ours = row.id
        if name != row.customer_name:
            values["customer_external_id"] = None
        written = _write(session, row.id, org_id, row.version, **values)
    if not written:
        session.rollback()
        raise Conflict("this extraction has an invoice already")
    record(
        session,
        actor=actor,
        action="invoice.confirmed",
        entity=f"extraction:{extraction_id}",
        refs={
            "org_id": org_id,
            "invoice_id": ours,
            "extraction_version": extraction.version,
            "name_changed": name != offered.customer_name,
        },
    )
    session.commit()


def try_again(
    session: Session,
    *,
    org_id: str,
    extraction_id: uuid.UUID,
    invoice_id: uuid.UUID,
    expected_version: int,
    customer: str,
    actor: str,
    now: datetime,
) -> None:
    """Put a failed invoice back in the queue, with a new round of attempts. The caller has checked
    that `actor` is an owner. Commits."""
    extraction = _load(session, org_id, extraction_id)
    row = latest(session, org_id, extraction_id)
    if row is None:
        raise NotFound("no such invoice")
    if (row.id, row.version) != (invoice_id, expected_version):
        raise Conflict("the invoice changed meanwhile")
    if not can_try_again(row, extraction):
        raise Conflict("only a failed invoice of the current version can be tried again")
    name = _usable_name(customer, row)
    changed, made = name != row.customer_name, row.attempts
    values: dict[str, Any] = {"state": InvoiceState.PENDING.value, "attempts": 0, "next_attempt_at": now}
    if changed:
        values.update(customer_name=name, customer_external_id=None, confirmed_by=actor)
    if not _write(session, invoice_id, org_id, expected_version, **values):
        session.rollback()
        raise Conflict("the invoice changed meanwhile")
    _record(session, "invoice.requeued", row, actor=actor, attempts=made, name_changed=changed)
    session.commit()


# --- the worker's steps ---------------------------------------------------------------------------


def _due(org_id: str, now: datetime):
    return and_(
        Invoice.org_id == org_id,
        or_(
            and_(Invoice.state == InvoiceState.PENDING.value, Invoice.next_attempt_at <= now),
            and_(Invoice.state == InvoiceState.SENDING.value, Invoice.claimed_at <= now - LEASE),
        ),
    )


def is_any_due(session: Session, org_id: str, now: datetime) -> bool:
    found = session.scalar(select(Invoice.id).where(_due(org_id, now)).limit(1)) is not None
    session.rollback()
    return found


def claim_next(session: Session, org_id: str, now: datetime) -> Claim | None:
    """Claim the invoice that has been due longest, or one whose worker is gone. Commits."""
    query = (
        select(Invoice)
        .where(_due(org_id, now))
        .order_by(Invoice.next_attempt_at, Invoice.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    while (row := session.scalar(query)) is not None:
        lost = row.claimed_at  # set only on a claim that a crash left
        over = lost is not None and row.attempts >= MAX_ATTEMPTS  # a failed attempt like any other
        claim = Claim(
            org_id=org_id,
            extraction_id=row.extraction_id,
            extraction_version=row.extraction_version,
            extraction_status=row.extraction_status,
            invoice=NewInvoice(
                id=row.id,
                round=row.request_round,
                customer_name=row.customer_name,
                number=row.number,
                issue_date=row.issue_date,
                due_date=row.due_date,
                total=row.total,
                currency=row.currency,
            ),
            customer_id=row.customer_external_id,
            create_started_at=utc(row.create_started_at),
            attempt=row.attempts + 1,
            version=row.version + 1,
        )
        if over:
            values = {"state": InvoiceState.FAILED.value, "claimed_at": None}
        else:
            values = {"state": InvoiceState.SENDING.value, "attempts": claim.attempt, "claimed_at": now}
        if lost is not None:
            values.update(last_attempt_at=lost, http_status=None, error_code=SyncError.WORKER_STOPPED.value)
        if not _write(session, row.id, org_id, row.version, **values):
            session.rollback()  # another worker was first
            continue
        if lost is not None:
            _record(
                session,
                "invoice.attempt",
                claim,
                attempt=row.attempts,
                outcome="failed" if over else "unknown",
                error_code=SyncError.WORKER_STOPPED.value,
            )
        if over:
            _record(session, "invoice.failed", claim, attempts=row.attempts)
        session.commit()
        if not over:
            return claim
    session.rollback()
    return None


def _is_unchanged(session: Session, claim: Claim) -> bool:
    row = session.execute(
        select(Extraction.version, Extraction.status).where(
            Extraction.id == claim.extraction_id, Extraction.org_id == claim.org_id
        )
    ).one_or_none()
    return row is not None and tuple(row) == (claim.extraction_version, claim.extraction_status)


def is_unchanged(session: Session, claim: Claim) -> bool:
    """Whether the extraction is still the one that was confirmed."""
    unchanged = _is_unchanged(session, claim)
    session.rollback()
    return unchanged


def cancel(session: Session, claim: Claim) -> bool:
    """End it without an invoice. False: the claim had run out. Commits."""
    made = claim.attempt if claim.customer_id else claim.attempt - 1  # this one may have changed nothing
    written = _write(
        session,
        claim.invoice.id,
        claim.org_id,
        claim.version,
        state=InvoiceState.CANCELLED.value,
        attempts=made,
        claimed_at=None,
    )
    if not written:
        session.rollback()
        return False
    _record(session, "invoice.cancelled", claim, attempts=made)
    session.commit()
    return True


def store_customer(session: Session, claim: Claim, customer_id: str) -> Claim | None:
    """None: the claim had run out. Commits."""
    if not _write(session, claim.invoice.id, claim.org_id, claim.version, customer_external_id=customer_id):
        session.rollback()
        return None
    session.commit()
    return replace(claim, customer_id=customer_id, version=claim.version + 1)


def begin_create(session: Session, claim: Claim, now: datetime) -> Claim | None:
    """The last look at the extraction before its invoice is sent. Notes that the create has begun,
    and renews the claim. None: the extraction changed, and the invoice is cancelled, or the claim had
    run out. Commits."""
    if not _is_unchanged(session, claim):
        session.rollback()
        cancel(session, claim)
        return None
    started = claim.create_started_at or now
    if not _write(
        session,
        claim.invoice.id,
        claim.org_id,
        claim.version,
        claimed_at=now,
        create_started_at=started,
    ):
        session.rollback()
        return None
    session.commit()
    return replace(claim, create_started_at=started, version=claim.version + 1)


def finish(
    session: Session, claim: Claim, receipt: Receipt, *, found: bool, now: datetime, latency_ms: int
) -> str | None:
    """Store the invoice that was made, or `found` from an earlier try. None: the claim had run out,
    and another worker will find this invoice. Commits."""
    written = _write(
        session,
        claim.invoice.id,
        claim.org_id,
        claim.version,
        state=InvoiceState.SYNCED.value,
        claimed_at=None,
        last_attempt_at=now,
        http_status=None,
        error_code=None,
        invoice_external_id=receipt.external_id,
        external_number=receipt.number,
        external_total=receipt.total,
    )
    if not written:
        session.rollback()
        return None
    _record(session, "invoice.attempt", claim, attempt=claim.attempt, outcome="synced", latency_ms=latency_ms)
    differs = receipt.total != claim.invoice.total
    _record(
        session, "invoice.synced", claim, attempts=claim.attempt, found_earlier=found, total_differs=differs
    )
    session.commit()
    return "synced"


def fail(
    session: Session, claim: Claim, problem: AccountingProblem, *, now: datetime, latency_ms: int
) -> str | None:
    """Store what went wrong: it waits for its next attempt, or has failed, or, if the connection
    ended, waits without having used up an attempt. None: the claim had run out. Commits."""
    values: dict[str, Any] = {"state": InvoiceState.PENDING.value}
    again = retry_at(claim.attempt, now, problem.wait_s) if problem.then is Then.RETRY else None
    if problem.then is Then.PAUSE:
        outcome, values["attempts"] = "paused", claim.attempt - 1
    elif again is not None:
        outcome, values["next_attempt_at"] = "will_retry", again
    else:
        outcome, values["state"] = "failed", InvoiceState.FAILED.value
    if problem.refused:
        values["request_round"] = claim.invoice.round + 1
    written = _write(
        session,
        claim.invoice.id,
        claim.org_id,
        claim.version,
        claimed_at=None,
        last_attempt_at=now,
        http_status=problem.http_status,
        error_code=problem.error.value,
        **values,
    )
    if not written:
        session.rollback()
        return None
    what = {"error_code": problem.error.value}
    if problem.http_status is not None:
        what["http_status"] = problem.http_status
    _record(
        session,
        "invoice.attempt",
        claim,
        attempt=claim.attempt,
        outcome=outcome,
        latency_ms=latency_ms,
        **what,
    )
    if outcome == "failed":
        _record(session, "invoice.failed", claim, attempts=claim.attempt)
    session.commit()
    return outcome


def note_pause(session: Session, org_id: str, error: SyncError, now: datetime) -> None:
    """Show on every invoice that is due why none goes out, without claiming one. Commits."""
    waiting = session.execute(
        update(Invoice)
        .where(Invoice.state == InvoiceState.PENDING.value, _due(org_id, now))
        .values(version=Invoice.version + 1, error_code=error.value, http_status=None)
        .execution_options(synchronize_session=False)
    ).rowcount
    record(
        session,
        actor=ACTOR,
        action="invoice.paused",
        entity=f"org:{org_id}",
        refs={"org_id": org_id, "error_code": error.value, "waiting": waiting},
    )
    session.commit()


def seen_at(invoice: Invoice) -> tuple[datetime | None, datetime | None]:
    """(last attempt, next attempt). There is a next one only while it waits."""
    waiting = invoice.state == InvoiceState.PENDING
    return utc(invoice.last_attempt_at), utc(invoice.next_attempt_at) if waiting else None
