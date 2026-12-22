"""Two backends read a document; a field is trusted only if both agree (ADR 0024)."""

from __future__ import annotations

import pytest

from app.cli import extract as extract_cli
from app.cli.eval_ocr import Memo
from app.domain.cross_check import DISAGREE, UNREADABLE, disagreements
from app.domain.extraction import Issue
from app.domain.fields import empty_document, parse_document
from app.domain.ocr import DocumentUnreadable, ModelCall, Unreadable
from app.ocr.fake import FakeOcrBackend, page
from app.services.extraction import extract_document, read_document
from tests.factories import audit_rows
from tests.test_documents import PDF
from tests.test_extraction_service import store
from tests.test_fields import INVOICE


def parsed(*text):
    return parse_document([page(1, *text)])


def test_the_same_reading_has_no_disagreement():
    assert disagreements(parsed(*INVOICE), parsed(*INVOICE)) == ()


def test_a_different_total_is_a_blocking_disagreement_on_that_field_only():
    other = [line.replace("1,240.00", "1,246.00") if "Total" in line else line for line in INVOICE]
    [issue] = disagreements(parsed(*INVOICE), parsed(*other))
    assert issue == Issue("total", DISAGREE) and issue.blocking


def test_one_backend_missing_a_value_is_a_disagreement_but_both_missing_agree():
    no_due = [line for line in INVOICE if "Due" not in line]
    assert [i.field for i in disagreements(parsed(*INVOICE), parsed(*no_due))] == ["due_date"]
    assert disagreements(parsed(*no_due), parsed(*no_due)) == ()


def test_vendor_case_and_spacing_do_not_disagree():
    shouted = [
        line.upper().replace("FROM:", "From:") if line.startswith("From:") else line for line in INVOICE
    ]
    assert disagreements(parsed(*INVOICE), parsed(*shouted)) == ()


def test_a_different_document_type_is_a_disagreement():
    quote = [line.replace("Invoice", "Quote").replace("INVOICE", "QUOTATION") for line in INVOICE]
    assert "doc_type" in {i.field for i in disagreements(parsed(*INVOICE), parsed(*quote))}


def test_an_empty_reading_disagrees_on_every_field_it_missed():
    fields = {i.field for i in disagreements(parsed(*INVOICE), empty_document())}
    assert {"vendor", "total", "currency", "doc_type"} <= fields


def clean():
    return FakeOcrBackend(page(1, *INVOICE))


def test_agreeing_backends_keep_the_clean_document_validated():
    reading = read_document(clean(), PDF, "application/pdf", cross_check_with=clean())
    assert reading.status.value == "validated" and reading.issues == ()
    assert reading.engine == "fake 1 + fake 1"


def test_disagreement_sends_a_clean_document_to_review_and_keeps_the_first_values():
    other = FakeOcrBackend(page(1, *[line.replace("1,240.00", "1,246.00") for line in INVOICE]))
    reading = read_document(clean(), PDF, "application/pdf", cross_check_with=other)
    assert reading.status.value == "needs_review"
    assert reading.issues == (Issue("total", DISAGREE),)
    assert {f.name: f.value for f in reading.parsed.fields}["total"] == "1240.00"


@pytest.mark.parametrize("code", list(Unreadable))  # a timeout and invalid model output among them
def test_a_second_backend_that_cannot_read_sends_the_document_to_review(code):
    gone = FakeOcrBackend(error=DocumentUnreadable(code))
    reading = read_document(clean(), PDF, "application/pdf", cross_check_with=gone)
    assert reading.status.value == "needs_review"
    assert reading.issues == (Issue("document", UNREADABLE),)


def test_if_the_first_backend_cannot_read_the_second_is_not_asked():
    first = FakeOcrBackend(error=DocumentUnreadable(Unreadable.TIMEOUT))
    second = clean()
    reading = read_document(first, PDF, "application/pdf", cross_check_with=second)
    assert reading.issues == (Issue("document", Unreadable.TIMEOUT.value),) and second.reads == []


def test_the_cross_check_is_stored_and_audited(session):
    other = FakeOcrBackend(page(1, *[line.replace("USD", "EUR") for line in INVOICE]))
    x = extract_document(session, clean(), org_id="acme", document_id=store(session), cross_check_with=other)
    assert x.status == "needs_review" and x.ocr_engine == "fake 1 + fake 1"
    assert {(i["field"], i["problem"]) for i in x.issues} >= {("currency", DISAGREE)}


def test_memo_reads_once_and_replays_calls_and_errors():
    call = ModelCall("m", 1, 5, True)
    inner = FakeOcrBackend(page(1, *INVOICE), calls=(call,))
    memo, seen = Memo(inner), []
    first = memo.read(PDF, "application/pdf", seen.append)
    assert memo.read(PDF, "application/pdf", seen.append) is first
    assert len(inner.reads) == 1 and seen == [call, call]  # live once, replayed once
    broken = Memo(FakeOcrBackend(error=DocumentUnreadable(Unreadable.TIMEOUT)))
    for _ in range(2):
        try:
            broken.read(PDF, "application/pdf")
        except DocumentUnreadable as exc:
            assert exc.code is Unreadable.TIMEOUT


def test_the_audit_row_has_field_names_only_never_values(session):
    other = FakeOcrBackend(page(1, *[line.replace("1,240.00", "1,246.00") for line in INVOICE]))
    extract_document(session, clean(), org_id="acme", document_id=store(session), cross_check_with=other)
    [row] = audit_rows(session, "extraction.create")
    text = str(row.payload)
    assert "total:backends_disagree" in text
    assert not any(value in text for value in ("1240", "1246", "1,240", "Acme", "INV-2026-1107"))


def test_cross_check_is_off_unless_asked(session):
    backend = clean()
    x = extract_document(session, backend, org_id="acme", document_id=store(session))
    assert x.status == "validated" and x.ocr_engine == "fake 1" and len(backend.reads) == 1


def test_cross_check_cannot_be_combined_with_the_vision_backend():
    with pytest.raises(SystemExit, match="do not combine"):
        extract_cli.main(["--backend", "vision", "--cross-check"])
