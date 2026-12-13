"""Attachment storage: limits, content types, dedup, and no download inside a transaction."""

from __future__ import annotations

import hashlib
import threading
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.db.base import Base
from app.db.models import AuditLog, Document, Message, MessageAttachment
from app.domain import documents
from app.domain.documents import MAX_DOCUMENT_BYTES, CheckedFile, Rejection, check_content, precheck
from app.domain.mail import InboundAttachment, InboundMessage
from app.mail.fake import FakeMailProvider
from app.services.ingest import fetch_and_store
from tests.conftest import _sqlite_engine, new_session

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
PDF = b"%PDF-1.4 synthetic"
PNG = b"\x89PNG\r\n\x1a\n synthetic"
JPEG = b"\xff\xd8\xff\xe0 synthetic"


def att(content=PDF, *, name="invoice.pdf", mime="application/pdf", size=None, inline=False, load=None):
    return InboundAttachment(name, mime, load or (lambda: content), size, inline)


def msg(n, *attachments):
    return InboundMessage(
        provider_id=f"m-{n}",
        thread_id=f"t-{n}",
        sender="a@example.com",
        subject="s",
        body="b",
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
        attachments=attachments,
    )


def ingest(session, *messages, org="acme"):
    return fetch_and_store(session, FakeMailProvider(messages), org_id=org, since=EPOCH)


def count(session, model):
    return session.scalar(select(func.count()).select_from(model))


# --- pure checks --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (PDF, "application/pdf"),
        (b"junk" + PDF, "application/pdf"),
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (b"", Rejection.EMPTY),
        (b"<html>not a pdf</html>", Rejection.TYPE_NOT_ALLOWED),
        (b"MZ executable", Rejection.TYPE_NOT_ALLOWED),
        (b"x" * 2000 + PDF, Rejection.TYPE_NOT_ALLOWED),
    ],
)
def test_content_type_comes_from_the_bytes(content, expected):
    result = check_content("invoice.pdf", content)
    assert (result.content_type if isinstance(result, CheckedFile) else result) == expected


def test_size_cap_is_inclusive():
    exact = PDF + b"x" * (MAX_DOCUMENT_BYTES - len(PDF))
    assert isinstance(check_content("a.pdf", exact), CheckedFile)
    assert check_content("a.pdf", exact + b"x") is Rejection.TOO_LARGE


@pytest.mark.parametrize(
    ("attachment", "expected"),
    [
        (att(), None),
        (att(mime="application/octet-stream"), None),  # common for PDFs; the bytes decide later
        (att(name="scan", mime="image/png"), None),
        (att(name="notes.txt", mime="text/plain"), Rejection.TYPE_NOT_ALLOWED),
        (att(size=MAX_DOCUMENT_BYTES), None),
        (att(size=MAX_DOCUMENT_BYTES + 1), Rejection.TOO_LARGE),
        (att(name="logo.png", mime="image/png", inline=True), Rejection.INLINE_IMAGE),
        (att(inline=True), None),  # some clients mark real PDFs inline
    ],
)
def test_precheck(attachment, expected):
    assert precheck(attachment) is expected


# --- storing --------------------------------------------------------------------------------------


def test_stores_the_bytes_and_links_the_message(session):
    result = ingest(session, msg(1, att(), att(PNG, name="scan\x00.png", mime="image/png")))
    assert (result.documents_stored, result.documents_reused, result.attachment_rejections) == (2, 0, ())
    doc = session.scalars(select(Document).where(Document.content_type == "application/pdf")).one()
    assert doc.org_id == "acme" and doc.content == PDF and doc.size_bytes == len(PDF)
    assert doc.sha256 == hashlib.sha256(PDF).hexdigest()
    message = session.scalars(select(Message)).one()
    links = session.scalars(select(MessageAttachment)).all()
    assert {x.filename for x in links} == {"invoice.pdf", "scan.png"}
    assert {(x.org_id, x.message_id) for x in links} == {("acme", message.id)}


def test_refused_files_never_block_their_message(session):
    def never():
        raise AssertionError("refused before downloading")

    result = ingest(
        session,
        msg(
            1,
            att(size=MAX_DOCUMENT_BYTES + 1, load=never),
            att(name="notes.txt", mime="text/plain", load=never),
            att(name="logo.png", mime="image/png", inline=True, load=never),
            att(b"x" * (MAX_DOCUMENT_BYTES + 1), size=10),  # the declared size lied
            att(b"MZ"),
            att(b""),
        ),
    )
    assert result.stored == 1 and count(session, Document) == 0
    assert result.attachment_rejections == (
        "too_large",
        "type_not_allowed",
        "inline_image",
        "too_large",
        "type_not_allowed",
        "empty",
    )


def test_count_cap_per_message(session, monkeypatch):
    monkeypatch.setattr("app.services.documents.MAX_DOCUMENTS_PER_MESSAGE", 2)
    result = ingest(session, msg(1, *(att(PDF + bytes([n])) for n in range(65, 69))))
    assert result.documents_stored == 2 and result.attachment_rejections == ("too_many", "too_many")
    assert documents.MAX_DOCUMENTS_PER_MESSAGE == 10


def test_same_bytes_are_stored_once_per_org(session):
    first = ingest(session, msg(1, att(), att(name="copy.pdf")), msg(2, att()))
    assert (first.documents_stored, count(session, MessageAttachment)) == (1, 2)
    later = ingest(session, msg(3, att(name="again.pdf")))
    assert (later.documents_stored, later.documents_reused) == (0, 1)
    assert count(session, Document) == 1 and count(session, MessageAttachment) == 3


def test_other_orgs_never_share_a_document(session):
    ingest(session, msg(1, att()), org="acme")
    ingest(session, msg(1, att()), org="globex")
    docs = session.scalars(select(Document)).all()
    assert {d.org_id for d in docs} == {"acme", "globex"} and len(docs) == 2
    for link in session.scalars(select(MessageAttachment)):
        assert session.get(Document, link.document_id).org_id == link.org_id


def test_known_messages_are_not_downloaded_again(session):
    loads = []
    message = msg(1, att(load=lambda: loads.append(1) or PDF))
    ingest(session, message)
    assert ingest(session, message).duplicates == 1
    assert len(loads) == 1


def test_no_transaction_is_open_during_a_download(session):
    open_during_load = []

    def load():
        open_during_load.append(session.in_transaction())
        return PDF

    ingest(session, msg(1, att(load=load)), msg(2, att(load=load)))
    assert open_during_load == [False, False]
    assert count(session, MessageAttachment) == 2


def test_failed_download_stores_nothing_and_is_retried(session):
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("reset")
        return PDF

    batch = (msg(1, att(PNG)), msg(2, att(load=flaky)))
    with pytest.raises(ConnectionError):
        ingest(session, *batch)
    assert count(session, Message) == count(session, Document) == 0
    failed = session.scalars(select(AuditLog)).one()
    assert failed.action == "mail.fetch_failed" and failed.payload["stage"] == "attachments"
    assert ingest(session, *batch).stored == 2


def test_audit_has_ids_and_codes_but_never_a_file_name(session):
    ingest(session, msg(1, att(name="Jane Doe passport.pdf"), att(b"MZ", name="Jane Doe.pdf")))
    row = session.scalars(select(AuditLog)).one()
    assert row.payload["document_ids"] == [str(session.scalars(select(Document.id)).one())]
    assert row.payload["attachment_rejections"] == ["type_not_allowed"]
    assert "Jane" not in str(row.payload)


def test_listing_documents_does_not_load_their_bytes(session):
    ingest(session, msg(1, att()))
    session.expunge_all()
    assert "content" not in session.scalars(select(Document)).one().__dict__


# --- concurrent dedup ------------------------------------------------------------------------------


def race_same_files(engine) -> None:
    """Two fetches store different messages carrying the same two files at the same moment, in
    opposite order. Both must succeed and link the same documents."""
    other = PDF + b" two"
    barrier = threading.Barrier(2, timeout=10)
    results, errors = [], []

    def run(n, files):
        def last():
            barrier.wait()  # both have looked up and downloaded: now both store
            return files[-1]

        try:
            with new_session(engine) as s:
                results.append(ingest(s, msg(n, att(files[0]), att(load=last))))
        except Exception as exc:  # reported by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=a) for a in ((1, (PDF, other)), (2, (other, PDF)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert sorted(r.stored for r in results) == [1, 1]
    assert sum(r.documents_stored for r in results) == 2
    assert sum(r.documents_reused for r in results) == 2
    with new_session(engine) as s:
        assert count(s, Document) == 2 and count(s, Message) == 2
        assert count(s, MessageAttachment) == 4


def test_concurrent_fetches_with_the_same_file(tmp_path):
    engine = _sqlite_engine(f"sqlite:///{tmp_path / 'race.db'}", begin="BEGIN IMMEDIATE")
    Base.metadata.create_all(engine)
    race_same_files(engine)
    engine.dispose()


@pytest.mark.parametrize(
    ("stored", "served"),
    [
        (documents.PDF, (documents.PDF, "pdf")),
        (documents.PNG, (documents.PNG, "png")),
        (documents.JPEG, (documents.JPEG, "jpg")),
        ("text/html", ("application/octet-stream", "bin")),
        ("", ("application/octet-stream", "bin")),
    ],
)
def test_download_type_allows_only_known_types(stored, served):
    assert documents.download_type(stored) == served
