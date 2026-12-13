"""Store knowledge-base files as masked, embedded chunks of one org (task 1.7, ADR 0014).

No transaction is open while a model is called. Every embedding call is audited and committed as
soon as it ends; audit rows carry ids and counts, never text or file names.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import KbChunk, KbDocument
from app.domain.ids import is_valid_org_id
from app.domain.kb import check_source, content_hash, prepare_chunks
from app.llm.embeddings import Embedder

EMBED_BATCH = 32
ACTOR = "system:kb"


class KbNotFound(LookupError):
    """The org has no document of that name."""


class KbConflict(RuntimeError):
    """Another run stored the same file at the same moment. Run it again."""


@dataclass(frozen=True)
class IngestResult:
    document_id: uuid.UUID
    outcome: str  # "created", "replaced" or "unchanged"
    chunks: int


def _check_org(org_id: str) -> None:
    if not is_valid_org_id(org_id):
        raise ValueError("org_id must be a lowercase slug or a UUID")


def _document(org_id: str, source: str):
    return select(KbDocument).where(KbDocument.org_id == org_id, KbDocument.source == source)


def _is_current(session: Session, document: KbDocument, sha256: str, model: str) -> bool:
    models = session.scalars(
        select(KbChunk.embedding_model)
        .where(KbChunk.document_id == document.id, KbChunk.org_id == document.org_id)
        .distinct()
    ).all()
    return document.sha256 == sha256 and models == [model]


def _embed(
    session: Session, embedder: Embedder, chunks: list[str], org_id: str, document_id: uuid.UUID
) -> list[tuple[float, ...]]:
    vectors: list[tuple[float, ...]] = []
    for start in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[start : start + EMBED_BATCH]
        refs = {"org_id": org_id, "kb_document_id": document_id, "purpose": "ingest", "inputs": len(batch)}
        row = {"actor": ACTOR, "action": "embedding.call", "entity": f"kb_document:{document_id}"}
        started = time.monotonic()
        try:
            response = embedder.embed(batch, kind="document")
        except Exception as exc:
            record(
                session,
                **row,
                model=embedder.model,
                latency_ms=int((time.monotonic() - started) * 1000),
                refs={**refs, "valid": False, "error": type(exc).__name__},
            )
            session.commit()
            raise
        record(
            session,
            **row,
            model=embedder.model,
            tokens=response.tokens,
            cost_usd=response.cost_usd,
            latency_ms=int((time.monotonic() - started) * 1000),
            refs={**refs, "valid": True},
        )
        session.commit()
        vectors.extend(response.vectors)
    return vectors


def ingest(session: Session, embedder: Embedder, *, org_id: str, source: str, content: bytes) -> IngestResult:
    """Add the file, or replace the org's document of the same name. A file whose masked text and
    embedding model are unchanged is left alone, with no model call."""
    _check_org(org_id)
    check_source(source)
    chunks = prepare_chunks(content)
    sha256 = content_hash(chunks)

    existing = session.scalar(_document(org_id, source))
    if existing is not None and _is_current(session, existing, sha256, embedder.model):
        result = IngestResult(existing.id, "unchanged", len(chunks))
        session.rollback()
        return result
    document_id = existing.id if existing is not None else uuid.uuid4()
    session.rollback()  # no transaction is open during the model calls

    vectors = _embed(session, embedder, chunks, org_id, document_id)
    try:
        # Locked, so two replacements of one document run one after the other.
        document = session.scalar(
            _document(org_id, source).with_for_update().execution_options(populate_existing=True)
        )
        replaced = 0
        if document is None:
            outcome = "created"
            document = KbDocument(id=document_id, org_id=org_id, source=source, sha256=sha256)
            session.add(document)
        else:
            outcome = "replaced"
            document.sha256 = sha256
            replaced = _delete_chunks(session, org_id, document.id)
        session.flush()
        session.add_all(
            KbChunk(
                org_id=org_id,
                document_id=document.id,
                position=position,
                text=text,
                embedding=list(vector),
                embedding_model=embedder.model,
            )
            for position, (text, vector) in enumerate(zip(chunks, vectors, strict=True))
        )
        record(
            session,
            actor=ACTOR,
            action="kb.ingest",
            entity=f"kb_document:{document.id}",
            refs={
                "org_id": org_id,
                "kb_document_id": document.id,
                "outcome": outcome,
                "chunks": len(chunks),
                "replaced_chunks": replaced,
            },
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise KbConflict("the document changed meanwhile; run the ingest again") from exc
    except Exception:
        session.rollback()
        raise
    return IngestResult(document.id, outcome, len(chunks))


def _delete_chunks(session: Session, org_id: str, document_id: uuid.UUID) -> int:
    return session.execute(
        delete(KbChunk).where(KbChunk.document_id == document_id, KbChunk.org_id == org_id)
    ).rowcount


def delete_document(session: Session, *, org_id: str, source: str) -> int:
    """Remove the org's document of that name with its chunks; return how many chunks."""
    _check_org(org_id)
    try:
        document = session.scalar(_document(org_id, source).with_for_update())
        if document is None:
            raise KbNotFound("no such document")
        chunks = _delete_chunks(session, org_id, document.id)
        session.delete(document)
        record(
            session,
            actor=ACTOR,
            action="kb.delete",
            entity=f"kb_document:{document.id}",
            refs={"org_id": org_id, "kb_document_id": document.id, "chunks": chunks},
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return chunks
