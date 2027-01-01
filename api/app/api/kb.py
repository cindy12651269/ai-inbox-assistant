"""The knowledge base (task 2.1): list the org's documents, search them (task 2.17), and add or
replace one. Not mounted in the public demo.

Any reviewer may list and search; only an owner may upload. The file is the raw request body and its name the
`X-File-Name` header, so that nothing is read before the caller is known. No answer and no audit row
quotes the file or its name.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import EmbedderDep, KnowledgeBaseDep, Reviewer, ReviewerDep, SessionDep, TokenFirstRoute
from app.api.paging import MAX_PAGE, before, encode_cursor
from app.db.audit import record
from app.db.models import KbChunk, KbDocument
from app.domain.kb import MAX_KB_DOCUMENTS, MAX_KB_FILE_BYTES, InvalidDocument, check_source
from app.retrieval.base import ModelCall
from app.retrieval.postgres import KnowledgeBaseError
from app.services import kb
from app.services.review import utc
from app.services.triage import CITATION_TEXT_MAX

router = APIRouter(prefix="/kb", tags=["knowledge base"])
# Its own router, for the order of checks: the token first, then the body.
query_router = APIRouter(prefix="/kb", tags=["knowledge base"], route_class=TokenFirstRoute)

MAX_QUESTION = 500
MAX_PASSAGES = 5


class KbDocumentOut(BaseModel):
    id: uuid.UUID
    name: str
    created_at: datetime  # when the name was first added; a replacement keeps it
    chunks: int


class KbDocumentPage(BaseModel):
    items: list[KbDocumentOut]
    next_cursor: str | None


class KbUploadOut(BaseModel):
    id: uuid.UUID
    name: str
    outcome: str  # "created", "replaced" or "unchanged"
    chunks: int


class KbQueryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUESTION)
    limit: int = Field(default=3, ge=1, le=MAX_PASSAGES)

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("the query is blank")
        return value


class PassageOut(BaseModel):
    id: str
    source: str
    text: str


class KbQueryOut(BaseModel):
    passages: list[PassageOut]


@query_router.post("/query", response_model=KbQueryOut)
def query_knowledge_base(
    req: KbQueryIn, session: SessionDep, reviewer: ReviewerDep, knowledge: KnowledgeBaseDep
) -> KbQueryOut:
    """The best passages for a question, by the same search as the drafts use. Nothing but the audit row
    of the model call is written. A POST, so that the question stays out of addresses and their logs.

    409 the knowledge base was embedded with another model, 502 the question could not be embedded."""
    calls: list[ModelCall] = []
    session.rollback()  # no transaction is open during the model call
    try:
        found = knowledge.search(reviewer.org_id, req.query, req.limit, on_call=calls.append)
    except KnowledgeBaseError as exc:
        raise HTTPException(409, str(exc)) from None
    except Exception:
        if not calls or calls[-1].error is None:
            raise  # not the model call
        raise HTTPException(502, "the question could not be embedded") from None
    finally:
        for call in calls:
            _audit_query(session, reviewer, call)
    return KbQueryOut(
        passages=[PassageOut(id=p.id, source=p.source, text=p.text[:CITATION_TEXT_MAX]) for p in found]
    )


def _audit_query(session: Session, reviewer: Reviewer, call: ModelCall) -> None:
    """The same row as triage writes for its search, without the question."""
    record(
        session,
        actor=reviewer.actor,
        action="embedding.call",
        entity=f"org:{reviewer.org_id}",
        model=call.model,
        tokens=call.tokens,
        cost_usd=call.cost_usd,
        latency_ms=call.latency_ms,
        refs={
            "org_id": reviewer.org_id,
            "purpose": "query",
            "inputs": 1,
            "valid": call.error is None,
            **({"error": call.error} if call.error else {}),
        },
    )
    session.commit()


@router.get("/documents", response_model=KbDocumentPage)
def list_documents(
    session: SessionDep,
    reviewer: ReviewerDep,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    cursor: str | None = None,
) -> KbDocumentPage:
    """Newest first, keyset-paginated on (created_at, id). No text."""
    chunks = and_(KbChunk.document_id == KbDocument.id, KbChunk.org_id == KbDocument.org_id)
    query = (
        select(KbDocument.id, KbDocument.source, KbDocument.created_at, func.count(KbChunk.id))
        .outerjoin(KbChunk, chunks)
        .where(KbDocument.org_id == reviewer.org_id)
        .group_by(KbDocument.id, KbDocument.source, KbDocument.created_at)
    )
    if cursor:
        query = query.where(before(KbDocument.created_at, KbDocument.id, cursor))
    rows = session.execute(
        query.order_by(KbDocument.created_at.desc(), KbDocument.id.desc()).limit(limit + 1)
    ).all()
    items = [
        KbDocumentOut(id=i, name=name, created_at=utc(created), chunks=count)
        for i, name, created, count in rows[:limit]
    ]
    last = items[-1] if len(rows) > limit else None
    return KbDocumentPage(items=items, next_cursor=encode_cursor(last.created_at, last.id) if last else None)


def _refuse(
    session: Session, reviewer: Reviewer, status: int, reason: str, message: str, size: int | None
) -> HTTPException:
    """Record the refusal (a code and a size, nothing of the file) and return what to raise."""
    session.rollback()
    record(
        session,
        actor=reviewer.actor,
        action="kb.upload_refused",
        entity=f"org:{reviewer.org_id}",
        refs={"org_id": reviewer.org_id, "reason": reason, "size_bytes": size},
    )
    session.commit()
    return HTTPException(status, message)


def _declared_size(request: Request) -> int | None:
    value = request.headers.get("content-length", "")
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 12 else None


async def _read_capped(request: Request) -> tuple[bytes, int]:
    """(the body, its size). Stops at the first piece that goes over the cap."""
    body = bytearray()
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_KB_FILE_BYTES:
            break
    return bytes(body), len(body)


@router.post("/documents", response_model=KbUploadOut)
async def upload_document(
    request: Request, session: SessionDep, reviewer: ReviewerDep, embedder: EmbedderDep
) -> KbUploadOut:
    """Add a .md or .txt file, or replace the org's document of the same name. Owner only.

    403 not an owner, 413 too large, 422 bad name or content, 409 the knowledge base is full or the
    document changed meanwhile, 502 it could not be embedded."""

    async def refuse(status: int, reason: str, message: str, size: int | None) -> HTTPException:
        return await run_in_threadpool(_refuse, session, reviewer, status, reason, message, size)

    too_large = f"the file is larger than {MAX_KB_FILE_BYTES} bytes"
    declared = _declared_size(request)
    # Everything that can be said without the body comes first.
    if reviewer.role != "owner":
        raise await refuse(403, "not_owner", "only an owner may upload", declared)
    try:
        name = check_source(request.headers.get("x-file-name", ""))
    except InvalidDocument as exc:
        raise await refuse(422, "bad_name", str(exc), declared) from None
    if declared is not None and declared > MAX_KB_FILE_BYTES:
        raise await refuse(413, "too_large", too_large, declared)

    await run_in_threadpool(session.rollback)  # no transaction is open while the body arrives
    content, size = await _read_capped(request)
    if size > MAX_KB_FILE_BYTES:
        raise await refuse(413, "too_large", too_large, size)
    try:
        result = await run_in_threadpool(
            kb.ingest,
            session,
            embedder,
            org_id=reviewer.org_id,
            source=name,
            content=content,
            actor=reviewer.actor,
            max_documents=MAX_KB_DOCUMENTS,
        )
    except InvalidDocument as exc:
        raise await refuse(422, "bad_content", str(exc), size) from None
    except kb.KbFull as exc:
        raise await refuse(409, "limit", str(exc), size) from None
    except kb.KbConflict:
        message = "the document changed meanwhile; upload it again"
        raise await refuse(409, "conflict", message, size) from None
    except kb.EmbeddingFailed:
        message = "the file could not be embedded; nothing was stored"
        raise await refuse(502, "embedding_failed", message, size) from None
    return KbUploadOut(id=result.document_id, name=name, outcome=result.outcome, chunks=result.chunks)
