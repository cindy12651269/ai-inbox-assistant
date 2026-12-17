"""Extraction runs with a fake OCR backend, plus the five synthetic PDFs through real Tesseract."""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest
from sqlalchemy import select

from app.cli.make_documents import SPECS, write_all
from app.db.models import AuditLog, Document, Extraction
from app.domain.documents import PDF as PDF_TYPE
from app.domain.documents import sniff
from app.domain.extraction import (
    FIELD_NAMES,
    MIN_CONFIDENCE,
    REQUIRED_FIELDS,
    DocType,
    status_for,
    validate_document,
)
from app.domain.fields import parse_document
from app.domain.ocr import DocumentUnreadable, OcrUnavailable, Unreadable
from app.fixtures import DOCUMENTS_DIR, document_bytes, gold
from app.ocr.fake import FakeOcrBackend, page
from app.ocr.images import page_images
from app.ocr.tesseract import TesseractBackend
from app.services.extraction import ExtractionSummary, extract_document, extract_new
from tests.conftest import new_session
from tests.factories import audit_rows
from tests.test_documents import PDF, att, ingest, msg
from tests.test_fields import INVOICE


def store(session, n=1, org="acme", content=PDF):
    ingest(session, msg(n, att(content)), org=org)
    return session.scalars(
        select(Document.id).where(Document.org_id == org).order_by(Document.created_at.desc())
    ).first()


def clean():
    return FakeOcrBackend(page(1, *INVOICE))


def test_clean_document_is_validated_with_confidence_and_page(session):
    doc = store(session)
    backend = clean()
    x = extract_document(session, backend, org_id="acme", document_id=doc)
    assert backend.reads == [(PDF, PDF_TYPE)]
    assert (x.status, x.doc_type, x.issues, x.version) == ("validated", "invoice", [], 1)
    assert [f["name"] for f in x.fields] == list(FIELD_NAMES)
    assert all(set(f) == {"name", "value", "confidence", "page"} for f in x.fields)
    assert all(f["confidence"] == 0.97 and f["page"] == 1 for f in x.fields)
    assert x.original_fields == x.fields and x.ocr_engine == "fake 1"


@pytest.mark.parametrize(
    ("lines", "confidence", "issues"),
    [
        (INVOICE, 0.84, {(n, "low_confidence") for n in FIELD_NAMES}),
        (INVOICE[:-1], 0.97, {("total", "missing"), ("currency", "missing")}),  # blocking
        (INVOICE[:4] + INVOICE[5:], 0.97, {("due_date", "not_found")}),  # non-blocking, still reviewed
        # no title line: the type is a guess, a non-blocking issue that is still reviewed
        (INVOICE[1:], 0.97, {("doc_type", "low_confidence")}),
        (("a cv",), 0.97, {("doc_type", "unknown"), *((n, "missing") for n in REQUIRED_FIELDS - {"vendor"}),
                           ("vendor", "low_confidence")}),
    ],
)  # fmt: skip
def test_any_issue_goes_to_the_review_queue(session, lines, confidence, issues):
    backend = FakeOcrBackend(page(1, *lines, confidence=confidence))
    x = extract_document(session, backend, org_id="acme", document_id=store(session))
    assert x.status == "needs_review"
    assert {(i["field"], i["problem"]) for i in x.issues} == issues


@pytest.mark.parametrize("code", list(Unreadable))
def test_unreadable_document_goes_to_a_human(session, code):
    store(session)
    assert (
        extract_new(session, FakeOcrBackend(error=DocumentUnreadable(code)), org_id="acme").needs_review == 1
    )
    x = session.scalars(select(Extraction)).one()
    assert x.issues == [{"field": "document", "problem": code.value}]
    assert [f["value"] for f in x.fields] == [None] * len(FIELD_NAMES)


def test_extract_new_takes_each_document_once(session):
    store(session, 1)
    store(session, 2, content=PDF + b"2")
    assert extract_new(session, clean(), org_id="acme").validated == 2
    again = clean()
    assert extract_new(session, again, org_id="acme").validated == 0 and again.reads == []


def test_missing_ocr_program_stops_the_run_and_keeps_the_document(session):
    store(session, 1)
    store(session, 2, content=PDF + b"2")
    backend = FakeOcrBackend(error=OcrUnavailable("install tesseract"))
    with pytest.raises(OcrUnavailable):
        extract_new(session, backend, org_id="acme")
    assert len(backend.reads) == 1
    assert session.scalars(select(Extraction)).all() == []
    assert [a.payload["error"] for a in audit_rows(session, "extraction.failed")] == ["OcrUnavailable"]
    assert extract_new(session, clean(), org_id="acme").validated == 2


def test_one_failing_document_does_not_block_the_others(session):
    store(session, 1)
    store(session, 2, content=PDF + b"2")

    class FailsOnce(FakeOcrBackend):
        def read(self, content, content_type, *args):
            result = super().read(content, content_type, *args)
            if len(self.reads) == 1:
                raise RuntimeError("secret text from the document")
            return result

    result = extract_new(session, FailsOnce(page(1, *INVOICE)), org_id="acme")
    assert (result.failed, result.validated) == (1, 1)
    (row,) = audit_rows(session, "extraction.failed")
    assert row.payload["error"] == "RuntimeError" and "secret" not in str(row.payload)
    assert extract_new(session, clean(), org_id="acme").validated == 1  # retried


def test_org_isolation(session):
    doc = store(session, org="globex")
    backend = clean()
    assert extract_new(session, backend, org_id="acme").validated == 0
    with pytest.raises(LookupError):
        extract_document(session, backend, org_id="acme", document_id=doc)
    assert backend.reads == []
    with pytest.raises(ValueError):
        extract_new(session, backend, org_id="Jane Doe")


def test_no_transaction_is_open_during_ocr(session):
    doc = store(session)
    backend, seen = clean(), []
    backend.on_read = lambda: seen.append(session.in_transaction())
    extract_document(session, backend, org_id="acme", document_id=doc)
    assert seen == [False]


def test_concurrent_run_creates_only_one_extraction(engine, session):
    doc = store(session)
    backend = clean()

    def rival():
        with new_session(engine) as s:
            assert extract_document(s, clean(), org_id="acme", document_id=doc) is not None

    backend.on_read = rival
    assert extract_document(session, backend, org_id="acme", document_id=doc) is None
    assert len(session.scalars(select(Extraction)).all()) == 1
    assert len(audit_rows(session, "extraction.create")) == 1


def test_audit_names_the_issues_but_never_a_value(session):
    backend = FakeOcrBackend(page(1, *INVOICE[:-1], "Total due: USD 1,240"))
    x = extract_document(session, backend, org_id="acme", document_id=store(session))
    (row,) = audit_rows(session, "extraction.create")
    assert row.payload["issues"] == ["total:low_confidence"]
    assert row.payload["extraction_id"] == str(x.id) and row.payload["pages"] == 1
    assert row.model == "fake 1" and row.latency_ms is not None
    everything = " ".join(str(a.payload) for a in audit_rows(session))
    for value in ("Acme", "INV-2026-1107", "1240", "1,240", "2026-11-09", "invoice.pdf"):
        assert value not in everything


# --- synthetic PDFs -----------------------------------------------------------------------------------


def test_committed_fixtures_match_the_generator(tmp_path):
    names = write_all(tmp_path)
    assert len(names) == 5 == len(SPECS)
    assert (tmp_path / "gold.json").read_text() == (DOCUMENTS_DIR / "gold.json").read_text()
    assert set(gold()) == set(names) == {p.name for p in DOCUMENTS_DIR.glob("*.pdf")}
    for name in names:
        assert sniff(document_bytes(name)) == PDF_TYPE
        assert set(gold()[name]["fields"]) == set(FIELD_NAMES)


_HAS_OCR = all(shutil.which(p) for p in ("tesseract", "pdftoppm", "pdfinfo"))
needs_ocr = pytest.mark.skipif(
    not _HAS_OCR and not os.environ.get("REQUIRE_OCR"), reason="tesseract or poppler not installed"
)


@needs_ocr
@pytest.mark.parametrize("name", sorted(gold()))
def test_real_tesseract_is_never_confidently_wrong(name):
    """Tesseract versions read differently, so the text is not asserted. Every gold value is either
    correct or sent to review: a wrong value never skips it."""
    result = TesseractBackend().read(document_bytes(name), PDF_TYPE)
    parsed = parse_document(result.pages)
    expected = gold()[name]
    wrong = [f for f in parsed.fields if f.value != expected["fields"][f.name]]
    assert [f.name for f in wrong if f.confidence >= MIN_CONFIDENCE] == []
    assert len(wrong) <= 3, "OCR read too little: is the page rendered at all?"
    wrong_type = parsed.doc_type != expected["doc_type"]
    assert not (wrong_type and parsed.doc_type_certain and parsed.doc_type != DocType.UNKNOWN)
    status = status_for(
        validate_document(parsed.doc_type, list(parsed.fields), doc_type_certain=parsed.doc_type_certain)
    )
    if wrong or wrong_type or expected["fields"]["total"] is None:
        assert status == "needs_review"


@needs_ocr
def test_real_tesseract_reports_broken_files():
    backend = TesseractBackend()
    for content, content_type in ((b"%PDF-1.4 broken", PDF_TYPE), (b"\x89PNG\r\n\x1a\n broken", "image/png")):
        with pytest.raises(DocumentUnreadable) as info:
            backend.read(content, content_type)
        assert info.value.code is Unreadable.CORRUPT


def test_any_image_decoding_error_is_a_corrupt_file(monkeypatch):
    """A truncated EXIF block raises struct.error, which is not an OSError or a ValueError."""
    import io
    import struct

    from PIL import Image, ImageOps

    from app.ocr.images import _image

    def broken_exif(image):
        raise struct.error("unpack requires a buffer of 4 bytes")

    out = io.BytesIO()
    Image.new("L", (20, 20)).save(out, "JPEG")
    monkeypatch.setattr(ImageOps, "exif_transpose", broken_exif)
    with pytest.raises(DocumentUnreadable) as info:
        _image(out.getvalue(), 2400)
    assert info.value.code is Unreadable.CORRUPT


@needs_ocr
def test_real_tesseract_refuses_long_encrypted_and_huge_files(monkeypatch):
    import io

    from PIL import Image
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.pdfgen.canvas import Canvas

    def pdf(pages, **kw):
        out = io.BytesIO()
        canvas = Canvas(out, **kw)
        for _ in range(pages):
            canvas.drawString(50, 50, "x")
            canvas.showPage()
        canvas.save()
        return out.getvalue()

    def code(content, content_type=PDF_TYPE):
        with pytest.raises(DocumentUnreadable) as info:
            TesseractBackend().read(content, content_type)
        return info.value.code

    assert code(pdf(11)) is Unreadable.TOO_MANY_PAGES
    assert code(pdf(1, encrypt=StandardEncryption("secret"))) is Unreadable.ENCRYPTED
    out = io.BytesIO()
    Image.new("L", (200, 200)).save(out, "PNG")
    monkeypatch.setattr("app.ocr.images.MAX_IMAGE_PIXELS", 100)
    assert code(out.getvalue(), "image/png") is Unreadable.IMAGE_TOO_LARGE


def test_a_render_timeout_kills_pdftoppm_and_leaves_no_files(tmp_path, monkeypatch):
    """A fake pdftoppm writes part of a page and hangs."""
    programs, scratch, pid_file = tmp_path / "bin", tmp_path / "scratch", tmp_path / "pid"
    programs.mkdir()
    scratch.mkdir()
    fake = programs / "pdftoppm"
    fake.write_text(
        f'#!/bin/sh\necho $$ > "{pid_file}"\nfor last; do :; done\necho x > "$last.pgm"\nexec sleep 30\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setattr("pdf2image.pdfinfo_from_bytes", lambda *a, **kw: {"Pages": 1})
    # Long enough for the fake program to start even on a loaded machine (1 s was flaky, #71).
    monkeypatch.setattr("app.ocr.images.PDF_TIMEOUT_S", 5)

    with pytest.raises(DocumentUnreadable) as info:
        list(page_images(b"%PDF-1.4", PDF_TYPE, 100))

    assert info.value.code is Unreadable.TIMEOUT
    assert list(scratch.iterdir()) == []
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


# --- repeated failure (task 1.11, ADR 0008) ----------------------------------------------------


class AlwaysBreaks(FakeOcrBackend):
    def read(self, content, content_type, *args):
        super().read(content, content_type, *args)
        raise RuntimeError("secret text from the document")


def test_a_document_that_fails_three_times_goes_to_review_instead_of_retrying_forever(session):
    doc = store(session, 1)
    backend = AlwaysBreaks(page(1, *INVOICE))
    for expected in ((1, 0), (1, 0), (0, 1)):  # (failed, given_up) of runs 1, 2 and 3
        result = extract_new(session, backend, org_id="acme")
        assert (result.failed, result.given_up) == expected
    assert len(backend.reads) == 3

    (row,) = session.scalars(select(Extraction)).all()
    assert row.document_id == doc and row.status == "needs_review"
    assert row.issues == [{"field": "document", "problem": "repeated_failure"}]
    assert all(f["value"] is None for f in row.fields)

    # A fourth run does not touch it.
    assert extract_new(session, backend, org_id="acme") == ExtractionSummary()
    assert len(backend.reads) == 3
    (state_change,) = audit_rows(session, "extraction.repeated_failure")
    assert state_change.payload["failures"] == 3
    moved = (state_change.payload["from_status"], state_change.payload["to_status"])
    assert moved == ("none", "needs_review")
    assert len(audit_rows(session, "extraction.failed")) == 3  # every failure is audited
    assert "secret" not in str([a.payload for a in session.scalars(select(AuditLog))])


def test_two_failures_then_success_is_not_given_up(session):
    store(session, 1)

    class BreaksTwice(FakeOcrBackend):
        def read(self, content, content_type, *args):
            result = super().read(content, content_type, *args)
            if len(self.reads) <= 2:
                raise RuntimeError("x")
            return result

    backend = BreaksTwice(page(1, *INVOICE))
    assert extract_new(session, backend, org_id="acme").failed == 1
    assert extract_new(session, backend, org_id="acme").failed == 1
    assert extract_new(session, backend, org_id="acme").validated == 1
    assert audit_rows(session, "extraction.repeated_failure") == []


def test_a_missing_ocr_program_never_counts_toward_giving_up(session):
    store(session, 1)
    backend = FakeOcrBackend(error=OcrUnavailable("install tesseract"))
    for _ in range(4):
        with pytest.raises(OcrUnavailable):
            extract_new(session, backend, org_id="acme")
    assert session.scalars(select(Extraction)).all() == []
    assert extract_new(session, clean(), org_id="acme").validated == 1


def test_failures_of_one_document_do_not_count_for_another(session):
    store(session, 1)
    store(session, 2, content=PDF + b"2")

    class BreaksOnFirst(FakeOcrBackend):
        def read(self, content, content_type, *args):
            result = super().read(content, content_type, *args)
            if content == PDF:
                raise RuntimeError("x")
            return result

    backend = BreaksOnFirst(page(1, *INVOICE))
    for _ in range(3):
        extract_new(session, backend, org_id="acme")
    statuses = sorted(e.status for e in session.scalars(select(Extraction)))
    assert statuses == ["needs_review", "validated"]
