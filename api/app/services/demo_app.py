"""What a demo visitor can do (ADR 0015): get the sample attachments and submit an email.

Reviewing uses the normal review services, scoped to the visitor's org. Nothing here can send."""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import DemoSession, Document, Extraction, Message
from app.db.org import org_scope
from app.domain.documents import CheckedFile, check_content
from app.domain.ocr import OcrBackend
from app.domain.pii import drop_invisible, mask
from app.fixtures import DOCUMENTS_DIR, KB_DIR
from app.llm.embeddings import Embedder
from app.retrieval.base import KnowledgeBase, OnModelCall, Passage
from app.services import demo, kb
from app.services.documents import store_documents
from app.services.extraction import extract_new

# Not "demo", the default org of the command line tools: whatever is in this org is public.
SHARED_ORG = "demo-shared"  # holds the knowledge base and the sample attachments every visitor sees
VISITOR = "visitor"
VISITOR_SENDER = "visitor@example.com"
SESSIONS_PER_DAY = 100  # each one copies the samples: bounds what strangers can make the database hold


class SharedKnowledgeBase:
    """Every visitor searches the one demo knowledge base, and can only read it."""

    def __init__(self, inner: KnowledgeBase) -> None:
        self._inner = inner

    def search(self, org_id: str, query: str, k: int, *, on_call: OnModelCall) -> list[Passage]:
        return self._inner.search(SHARED_ORG, query, k, on_call=on_call)


def seed_shared(session: Session, embedder: Embedder, backend: OcrBackend) -> tuple[int, int]:
    """Ingest the demo knowledge base and read the sample attachments. Safe to run again."""
    with org_scope(session, SHARED_ORG):
        files = sorted(KB_DIR.glob("*.md"))
        for path in files:
            kb.ingest(session, embedder, org_id=SHARED_ORG, source=path.name, content=path.read_bytes())
        checked: dict[str, CheckedFile] = {}
        for path in sorted(DOCUMENTS_DIR.glob("*.pdf")):
            result = check_content(path.name, path.read_bytes())
            if not isinstance(result, CheckedFile):
                raise ValueError(f"a sample attachment was refused: {result}")
            checked[result.sha256] = result
        store_documents(session, SHARED_ORG, checked)
        session.commit()
        extract_new(session, backend, org_id=SHARED_ORG)
    return len(files), len(checked)


def sessions_left(session: Session, *, now: datetime) -> bool:
    made = (
        select(func.count()).select_from(DemoSession).where(DemoSession.created_at > now - timedelta(days=1))
    )
    return session.scalar(made) < SESSIONS_PER_DAY


class NoSessionsLeft(Exception):
    """Today's cap on new sessions is reached."""


def shared_samples(session: Session) -> list[Extraction]:
    query = select(Extraction).where(Extraction.org_id == SHARED_ORG)
    return list(session.scalars(query.order_by(Extraction.created_at, Extraction.id)))


def new_visitor(session: Session, *, now: datetime, ttl: timedelta) -> str:
    """A new session with its own copy of the sample attachments. Commits.

    The cap is counted under the demo lock and the session row is written before it is released,
    so visitors arriving together cannot overshoot it."""
    demo.lock(session)
    if not sessions_left(session, now=now):
        session.rollback()
        raise NoSessionsLeft
    org_id = demo.create_session(session, now=now, ttl=ttl)
    with org_scope(session, SHARED_ORG):
        samples = []
        for sample in shared_samples(session):
            source = session.scalars(select(Document).where(Document.id == sample.document_id)).one()
            samples.append((sample, source, source.content))  # the content is loaded on access
    with org_scope(session, org_id):
        copied = []
        for sample, source, content in samples:
            document = Document(
                id=uuid.uuid4(),
                org_id=org_id,
                sha256=source.sha256,
                content_type=source.content_type,
                size_bytes=source.size_bytes,
                content=content,
            )
            session.add(document)
            session.flush()
            extraction = Extraction(
                id=uuid.uuid4(),
                org_id=org_id,
                document_id=document.id,
                status=sample.status,
                doc_type=sample.doc_type,
                fields=sample.original_fields,
                original_fields=sample.original_fields,
                issues=sample.issues,
                ocr_engine=sample.ocr_engine,
                version=1,
            )
            session.add(extraction)
            copied.append(extraction.id)
        record(
            session,
            actor=demo.ACTOR,
            action="demo.samples",
            entity=f"org:{org_id}",
            refs={"org_id": org_id, "extraction_ids": copied},
        )
        session.commit()
    return org_id


def clean(text: str) -> str:
    """What a visitor typed, as it is stored and sent to the model: masked, without control
    characters, and with runs of spaces closed up so that they cannot hide a number."""
    text = text.replace("\r\n", "\n")
    text = "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs") else " " for c in text)
    # Before closing up spaces: invisible characters between spaces would keep them apart.
    text = drop_invisible(text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Masked before the rewrites as well as after, so that joining lines cannot unmask anything.
    text = mask(text)
    # An address broken at the "@", and a number grouped with "," or "*", are read as one.
    text = re.sub(r"(?<![ \n])[ \n]{0,2}@[ \n]{0,2}(?=[\w-]+\.\w)", "@", text)
    text = re.sub(r"(?<![0-9])([0-9]{3})[,*]([0-9]{3})[,*]([0-9]{4})(?![0-9])", r"\1-\2-\3", text)
    return mask(text.strip())


def add_email(session: Session, *, org_id: str, subject: str, body: str, now: datetime) -> uuid.UUID:
    """Store the visitor's email, already cleaned. Commits."""
    message = Message(
        id=uuid.uuid4(),
        org_id=org_id,
        provider="demo",
        provider_id=str(uuid.uuid4()),
        thread_id=str(uuid.uuid4()),
        sender=VISITOR_SENDER,
        subject=subject,
        body=body,
        received_at=now,
        source="email",
    )
    session.add(message)
    record(
        session,
        actor=VISITOR,
        action="demo.email",
        entity=f"message:{message.id}",
        refs={"org_id": org_id, "message_id": message.id},
    )
    session.commit()
    return message.id
