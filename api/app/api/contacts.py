"""CSV contact import (task 2.8, ADR 0036). Owner only, and not mounted in the public demo.

Three calls, each with the file as the raw request body: read its columns, preview, import. The
server keeps no file. The file's name is never asked for, and the digest is a header because query
strings are written to access logs. The preview shows the file's content to the person who sent it;
no other answer, no log and no audit row repeats any of it.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import ClockDep, Reviewer, ReviewerDep, SessionDep
from app.db.audit import record
from app.domain import contact_import as rules
from app.domain.consent import zone_names
from app.services import contact_import as service

router = APIRouter(prefix="/contacts/import", tags=["contacts"])

ColumnChoice = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,20}:[0-9]{1,2}$")]
ColumnsQuery = Annotated[list[ColumnChoice], Query(max_length=len(rules.FIELDS))]
ZoneQuery = Annotated[str, Query(max_length=64)]


class ColumnsOut(BaseModel):
    columns: list[str]
    mapping: dict[str, int]  # field -> column, a suggestion
    rows: int
    empty_rows: int
    timezones: list[str]


class PreviewRow(BaseModel):
    row: int
    outcome: str  # "new", "updated" or "unchanged"
    email: str
    name: str | None
    phone: str | None
    last_interaction_on: date | None
    timezone: str
    consents: list[str]
    opted_out: bool
    gained: list[str]
    lost: list[str]
    revoked: list[str]  # taken back, now or before: a file cannot grant these again


class RowErrorOut(BaseModel):
    row: int
    column: int | None
    reason: str
    asks_to_stop: bool
    suggestion: str | None


class PreviewOut(BaseModel):
    digest: str
    counts: dict[str, int]
    empty_rows: int
    ignored_columns: list[int]
    rows: list[PreviewRow]  # the first ones, as they would be stored
    errors: list[RowErrorOut]  # all of them


class ImportOut(BaseModel):
    import_id: uuid.UUID
    counts: dict[str, int]


class _Refused(Exception):
    def __init__(self, status: int, reason: str, message: str) -> None:
        super().__init__(reason)
        self.status, self.reason, self.message = status, reason, message

    def answer(self) -> HTTPException:
        return HTTPException(self.status, {"reason": self.reason, "message": self.message})


async def _body(request: Request, session: Session, reviewer: Reviewer) -> tuple[bytes, int]:
    """(the file, its size), read only for an owner and only up to the cap."""
    if reviewer.role != "owner":
        raise _Refused(403, "not_owner", "only an owner may import contacts")
    too_large = _Refused(413, "too_large", f"the file is larger than {rules.MAX_FILE_BYTES} bytes")
    if (_declared_size(request) or 0) > rules.MAX_FILE_BYTES:
        raise too_large
    await run_in_threadpool(session.rollback)  # no transaction is open while the body arrives
    body = bytearray()
    async for piece in request.stream():
        body += piece
        if len(body) > rules.MAX_FILE_BYTES:
            raise too_large
    return bytes(body), len(body)


def _declared_size(request: Request) -> int | None:
    value = request.headers.get("content-length", "")
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 12 else None


def _read(content: bytes, column: list[str], timezone: str) -> tuple[rules.Table, rules.Reading]:
    """Parse and validate. No contact is needed, so no lock is held and no transaction is open."""
    try:
        table = rules.read_table(content)
        pairs = [(name, int(at)) for name, _, at in (c.partition(":") for c in column)]
        mapping = rules.check_mapping(pairs, len(table.header))
        return table, rules.read_rows(content, table, mapping, rules.check_zone(timezone))
    except rules.InvalidFile as exc:
        problem = _Refused(422, exc.reason, str(exc))
    except rules.InvalidMapping as exc:
        problem = _Refused(422, "bad_choice", str(exc))
    raise problem


def _in_database(work: Callable[[], Any]) -> Any:
    try:
        return work()
    except service.ImportChanged:
        problem = _Refused(
            409, "changed", "the contacts or the file changed since the preview; nothing was imported"
        )
    except service.NothingToImport:
        problem = _Refused(422, "nothing_to_import", "every contact in the file is already up to date")
    except service.ImportBusy:
        problem = _Refused(503, "busy", "the contacts are in use right now; nothing was imported")
    except service.ImportFailed:
        problem = _Refused(500, "failed", "the contacts could not be read or stored; nothing was imported")
    raise problem


@router.post("/columns", response_model=ColumnsOut)
async def read_columns(request: Request, session: SessionDep, reviewer: ReviewerDep) -> ColumnsOut:
    """The column names, and which field each one looks like. Writes nothing."""
    try:
        content, _ = await _body(request, session, reviewer)
        try:
            table = await run_in_threadpool(rules.read_table, content)
        except rules.InvalidFile as exc:
            raise _Refused(422, exc.reason, str(exc)) from None
    except _Refused as refused:
        raise refused.answer() from None
    return ColumnsOut(
        columns=list(table.header),
        mapping=rules.suggest_mapping(table.header),
        rows=len(table.rows),
        empty_rows=table.empty_rows,
        timezones=sorted(zone_names()),
    )


@router.post("/preview", response_model=PreviewOut)
async def preview_import(
    request: Request,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    column: ColumnsQuery,
    timezone: ZoneQuery,
) -> PreviewOut:
    """What the import would do. `column` is `field:position`, once per field. Writes nothing."""
    try:
        content, _ = await _body(request, session, reviewer)
        table, reading = await run_in_threadpool(_read, content, column, timezone)

        def work() -> service.Preview:
            return service.preview(session, org_id=reviewer.org_id, reading=reading, now=clock())

        result = await run_in_threadpool(_in_database, work)
    except _Refused as refused:
        raise refused.answer() from None
    return PreviewOut(
        digest=result.digest,
        counts=result.plan.counts(),
        empty_rows=table.empty_rows,
        ignored_columns=sorted(set(range(len(table.header))) - set(reading.mapping.values())),
        rows=[_shown(change) for change in result.plan.changes[: rules.PREVIEW_ROWS]],
        errors=[RowErrorOut(**asdict(error)) for error in result.plan.errors],
    )


def _shown(change: rules.Change) -> PreviewRow:
    return PreviewRow(
        row=change.row,
        outcome=change.outcome,
        email=change.email,
        **{
            **asdict(change.after),
            "consents": sorted(change.after.consents),
            "revoked": sorted(change.after.revoked),
        },
        gained=change.gained,
        lost=change.lost,
    )


@router.post("", response_model=ImportOut)
async def run_import(
    request: Request,
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    column: ColumnsQuery,
    timezone: ZoneQuery,
    confirmed: Annotated[str, Query(max_length=40)] = "",
    x_import_digest: Annotated[str, Header(max_length=64)] = "",
) -> ImportOut:
    """Import the valid rows of the file that was previewed, all or none of them. `confirmed` is the
    version of the consent statement the person agreed to.

    403 not an owner, 413 too large, 422 bad file or choice, not confirmed or nothing to do, 409 the
    result is not the previewed one, 503 the contacts are in use."""
    size: int | None = _declared_size(request)
    try:
        content, size = await _body(request, session, reviewer)
        if confirmed != rules.CONSENT_STATEMENT:
            raise _Refused(422, "not_confirmed", "confirm that these contacts agreed to be contacted")
        _, reading = await run_in_threadpool(_read, content, column, timezone)

        def work() -> service.ImportResult:
            return service.run(
                session,
                org_id=reviewer.org_id,
                reading=reading,
                expected=x_import_digest,
                actor=reviewer.actor,
                now=clock(),
            )

        result = await run_in_threadpool(_in_database, work)
    except _Refused as refused:
        await run_in_threadpool(_audit_refusal, session, reviewer, refused.reason, size)
        raise refused.answer() from None
    return ImportOut(import_id=result.import_id, counts=result.counts)


def _audit_refusal(session: Session, reviewer: Reviewer, reason: str, size: int | None) -> None:
    session.rollback()
    record(
        session,
        actor=reviewer.actor,
        action="contact.import_refused",
        entity=f"org:{reviewer.org_id}",
        refs={"org_id": reviewer.org_id, "reason": reason, "size_bytes": size},
    )
    session.commit()
