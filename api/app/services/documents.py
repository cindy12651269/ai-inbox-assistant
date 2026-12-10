"""Download, check and store message attachments (task 1.6a, ADR 0008).

Two separate steps, so that no database transaction is open during a download:
`download` (network, no database), then `store_documents` (database, no network).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from app.db.models import Document
from app.domain.documents import MAX_DOCUMENTS_PER_MESSAGE, CheckedFile, Rejection, check_content, precheck
from app.domain.mail import InboundMessage

_INSERT = {"postgresql": postgresql.insert, "sqlite": sqlite.insert}


@dataclass(frozen=True)
class Downloaded:
    files: tuple[CheckedFile, ...] = ()
    rejections: tuple[Rejection, ...] = ()


def download(message: InboundMessage) -> Downloaded:
    """Fetch and check every attachment of one message. Never touches the database.

    A refused file is reported, not raised: it must not keep its message from being stored. An
    error while downloading propagates, so the batch is retried instead of losing the file.
    """
    files: dict[str, CheckedFile] = {}
    rejections: list[Rejection] = []
    loaded = 0
    for attachment in message.attachments:
        if reason := precheck(attachment):
            rejections.append(reason)
            continue
        if loaded >= MAX_DOCUMENTS_PER_MESSAGE:
            rejections.append(Rejection.TOO_MANY)
            continue
        loaded += 1
        checked = check_content(attachment.filename, attachment.load())
        if isinstance(checked, Rejection):
            rejections.append(checked)
        else:
            files.setdefault(checked.sha256, checked)  # the same file twice on one message: one link
    return Downloaded(tuple(files.values()), tuple(rejections))


@dataclass(frozen=True)
class StoredDocument:
    id: uuid.UUID
    created: bool  # False when the org already had these bytes


def store_documents(
    session: Session, org_id: str, files: Mapping[str, CheckedFile]
) -> dict[str, StoredDocument]:
    """Insert each file unless the org already has its bytes; return the document per sha256.

    Safe when another transaction stores the same file at the same moment: ON CONFLICT DO NOTHING
    waits for that transaction, and its row is then read and reused. Rows are inserted in sha256
    order, so two batches that share several files cannot deadlock on them. Does not commit.
    """
    insert = _INSERT[session.get_bind().dialect.name]
    out: dict[str, StoredDocument] = {}
    for sha in sorted(files):
        f = files[sha]
        created = session.scalar(
            insert(Document)
            .values(
                id=uuid.uuid4(),
                org_id=org_id,
                sha256=sha,
                content_type=f.content_type,
                size_bytes=len(f.content),
                content=f.content,
            )
            .on_conflict_do_nothing(index_elements=["org_id", "sha256"])
            .returning(Document.id)
        )
        if created is not None:
            out[sha] = StoredDocument(created, True)
            continue
        existing = session.scalars(
            select(Document.id).where(Document.org_id == org_id, Document.sha256 == sha)
        ).one()
        out[sha] = StoredDocument(existing, False)
    return out
