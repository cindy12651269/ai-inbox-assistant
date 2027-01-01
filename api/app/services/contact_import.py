"""Preview and run a CSV contact import (task 2.8, ADR 0036). The rules are in
`domain.contact_import`; this reads and writes the contacts.

The preview writes nothing. The import is one transaction: it takes the org's import lock, locks the
contacts it names, works out the result again and writes only if that is what was previewed. A send
to one of these contacts waits for it, so everything that needs no contact is done before.

A database error is never passed on. `hide_parameters` removes the statement's parameters, not the
values Postgres itself writes into the DETAIL line of a violation. Postgres leaves that line out for a
role under row level security, but that is not ours to rely on.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Row as DbRow
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Contact
from app.domain.contact_import import CONSENT_STATEMENT, Change, Details, Plan, Reading, digest, plan

# The first key of a two-key advisory lock, unlike those of the other services.
_LOCK_CLASS = 0x4349
# For each lock, the advisory one included, and for each statement, which bounds the wait for many
# locks one after another. Both end with the transaction.
LOCK_TIMEOUT_MS = 5_000
STATEMENT_TIMEOUT_MS = 10_000
INSERT_BATCH = 500
# lock_not_available, query_canceled (statement_timeout), deadlock_detected
_BUSY = {"55P03", "57014", "40P01"}


class ImportChanged(RuntimeError):
    """The import would not do what the preview showed. Nothing was written."""


class ImportBusy(RuntimeError):
    """The contacts are locked by someone else for too long. Nothing was written."""


class NothingToImport(RuntimeError):
    """No contact would change."""


class ImportFailed(RuntimeError):
    """The database refused. Only its error code is kept."""


@dataclass(frozen=True)
class Preview:
    plan: Plan
    digest: str


@dataclass(frozen=True)
class ImportResult:
    import_id: uuid.UUID
    counts: dict[str, int]


def _without_values[T](session: Session, work: Callable[[], T]) -> T:
    """Run `work`, and turn a database error into one that holds no value. It is raised after the
    `except`, so the original is not even its `__context__`, which some error reporters print."""
    problem: Exception
    try:
        return work()
    except IntegrityError as exc:
        state = _sqlstate(exc)
        # Unique: a contact was created since they were read. Anything else is a bug.
        unique = state == "23505" or (state is None and "UNIQUE" in str(exc.orig))
        problem = ImportChanged("a contact was added meanwhile") if unique else _failed(state)
    except DBAPIError as exc:
        state = _sqlstate(exc)
        problem = ImportBusy("the contacts are in use") if state in _BUSY else _failed(state)
    session.rollback()
    raise problem


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _failed(state: str | None) -> ImportFailed:
    return ImportFailed(f"the import failed in the database ({state or 'unknown'})")


def preview(session: Session, *, org_id: str, reading: Reading, now: datetime) -> Preview:
    result, _ = _without_values(session, lambda: _plan(session, org_id, reading, now, lock=False))
    session.rollback()  # it only read
    return Preview(result, digest(reading, result))


def run(
    session: Session, *, org_id: str, reading: Reading, expected: str, actor: str, now: datetime
) -> ImportResult:
    """Write the valid rows, or raise and write nothing. Commits."""
    session.rollback()  # the locks begin with a transaction of their own

    def work() -> ImportResult:
        _lock_org(session, org_id)
        result, ids = _plan(session, org_id, reading, now, lock=True)
        if digest(reading, result) != expected:
            raise ImportChanged("the file, the choices or the contacts are not those of the preview")
        if not result.to_write:
            raise NothingToImport("every contact in the file is already up to date")
        import_id, counts = uuid.uuid4(), result.counts()
        _write(session, org_id, result.to_write, ids, now)
        _audit(session, org_id, import_id, result.to_write, ids, counts, actor)
        session.commit()
        return ImportResult(import_id, counts)

    try:
        return _without_values(session, work)
    except (ImportChanged, NothingToImport):
        session.rollback()  # let go of the locks now
        raise


def _lock_org(session: Session, org_id: str) -> None:
    """One import at a time per org, and no endless wait for any lock of this transaction."""
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text(
            "SELECT set_config('lock_timeout', :lock, true),"
            " set_config('statement_timeout', :statement, true)"
        ),
        {"lock": f"{LOCK_TIMEOUT_MS}ms", "statement": f"{STATEMENT_TIMEOUT_MS}ms"},
    )
    session.execute(
        text("SELECT pg_advisory_xact_lock(:class, hashtext(:org))"), {"class": _LOCK_CLASS, "org": org_id}
    )


def _plan(
    session: Session, org_id: str, reading: Reading, now: datetime, *, lock: bool
) -> tuple[Plan, dict[str, uuid.UUID]]:
    """(what the rows do, the ids of the contacts that exist). Reads columns, not entities, so nothing
    comes from the session's memory."""
    query = (
        select(
            Contact.id,
            Contact.email,
            Contact.name,
            Contact.phone,
            Contact.last_interaction_on,
            Contact.timezone,
            Contact.consents,
            Contact.opted_out,
            Contact.revoked,
        )
        .where(Contact.org_id == org_id, Contact.email.in_([row.email for row in reading.rows]))
        .order_by(Contact.email)  # always the same order, so that two lockers cannot deadlock
    )
    found = session.execute(query.with_for_update() if lock else query).all()
    result = plan(reading, {row.email: _details(row) for row in found}, now)
    return result, {row.email: row.id for row in found}


def _details(row: DbRow) -> Details:
    return Details(
        name=row.name,
        phone=row.phone,
        last_interaction_on=row.last_interaction_on,
        timezone=row.timezone,
        consents=frozenset(row.consents),
        opted_out=row.opted_out,
        revoked=frozenset(row.revoked),
    )


def _write(
    session: Session, org_id: str, changes: list[Change], ids: dict[str, uuid.UUID], now: datetime
) -> None:
    """In batches: every sender waits while this runs. Adds the ids of the new contacts to `ids`."""
    new = [c for c in changes if c.before is None]
    ids.update({c.email: uuid.uuid4() for c in new})

    def values(c: Change) -> dict[str, Any]:
        after = {
            **asdict(c.after),
            "consents": sorted(c.after.consents),
            "revoked": sorted(c.after.revoked),
        }
        return {"id": ids[c.email], **after, "updated_at": now}

    for start in range(0, len(new), INSERT_BATCH):
        rows = [{**values(c), "org_id": org_id, "email": c.email} for c in new[start : start + INSERT_BATCH]]
        session.execute(insert(Contact).values(rows))
    if old := [values(c) for c in changes if c.before is not None]:
        session.execute(update(Contact), old)  # by primary key, sent together (psycopg's pipeline)


def _audit(
    session: Session,
    org_id: str,
    import_id: uuid.UUID,
    changes: list[Change],
    ids: dict[str, uuid.UUID],
    counts: dict[str, int],
    actor: str,
) -> None:
    """One row per changed contact and one for the import: ids, channels, field names and counts."""
    for c in changes:
        contact_id = ids[c.email]
        record(
            session,
            actor=actor,
            action="contact.create" if c.before is None else "contact.update",
            entity=f"contact:{contact_id}",
            refs={
                "org_id": org_id,
                "contact_id": contact_id,
                "import_id": import_id,
                "consents": sorted(c.after.consents),
                "opted_out": c.after.opted_out,
                "revoked": sorted(c.after.revoked),
                "fields": c.fields,
            },
        )
    session.flush()
    record(
        session,
        actor=actor,  # who confirmed that these people agreed to be contacted
        action="contact.import",
        entity=f"contact_import:{import_id}",
        refs={
            "org_id": org_id,
            "import_id": import_id,
            "consent_statement": CONSENT_STATEMENT,
            **{"created" if name == "new" else name: count for name, count in counts.items()},
        },
    )
