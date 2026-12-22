"""Eval scoring with fake backends: above all, a confident wrong value must count as a safety failure."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.cli import eval_ocr
from app.cli.eval_ocr import finish
from app.cli.make_documents import EXTRA_SPECS, SPECS
from app.config import Settings
from app.db.base import Base
from app.db.session import make_engine
from app.domain.ocr import DocumentUnreadable, ModelCall, OcrResult, OcrUnavailable, Unreadable
from app.domain.ocr_eval import ITEMS, BackendReport, render_backend
from app.fixtures import OCR_EVAL_DIR, document_bytes, gold, ocr_eval_cases
from app.ocr.fake import page
from tests.conftest import new_session
from tests.factories import audit_rows

SPEC_OF = {document_bytes(s.filename): s for s in SPECS} | {
    (OCR_EVAL_DIR / s.filename).read_bytes(): s for s in EXTRA_SPECS
}
N = len(SPECS)
FIVE = {name: (document_bytes(name), expected) for name, expected in gold().items()}


def evaluate(label, backend, *args, **kwargs):
    """The scoring tests below are written for the five original documents."""
    return eval_ocr.evaluate(label, backend, *args, cases=FIVE, **kwargs)


class Scripted:
    """Reads each synthetic PDF perfectly, except for the given changes. A change is a function on the
    lines, an exception, or a confidence."""

    name = "scripted"

    def __init__(self, changes=None, call=None, psm=None):
        self.changes, self.call = changes or {}, call

    def read(self, content, content_type, on_call=None):
        spec = SPEC_OF[content]
        change = self.changes.get(spec.filename)
        if self.call is not None:
            on_call(self.call)
        if isinstance(change, Exception):
            raise change
        lines = [spec.title, *(line for line in spec.lines if line)]
        if callable(change):
            lines = change(lines)
        return OcrResult("scripted", (page(1, *lines, confidence=change if type(change) is float else 0.97),))


def test_the_wider_sample_matches_its_specs_and_a_perfect_reader_never_skips_review():
    cases = ocr_eval_cases()
    assert len(cases) == len(SPECS) + len(EXTRA_SPECS) == 20
    for spec in EXTRA_SPECS:
        assert cases[spec.filename][1] == {"doc_type": spec.doc_type, "fields": spec.fields}
    report = eval_ocr.evaluate("x", Scripted())
    assert (report.skipped_review, report.unflagged) == (0, 0)
    assert len(report.documents) == 20


def swap(old, new):
    return lambda lines: [line.replace(old, new) for line in lines]


INV, SCAN, QUOTE, NO_TOTAL, EUR = (s.filename for s in SPECS)


def test_a_perfect_reader():
    report = evaluate("x", Scripted())
    assert (report.correct, report.total) == (N * len(ITEMS), 35)
    assert (report.validated, report.skipped_review, report.unflagged) == (4, 0, 0)
    assert [d.name for d in report.documents if not d.validated] == [NO_TOTAL]


def test_a_confident_wrong_value_is_a_safety_failure(tmp_path, capsys):
    """The misread number looks normal, so the document is validated and no human sees it."""
    report = evaluate("x", Scripted({INV: swap("INV-2026-1107", "INV-2026-1101")}))
    (doc,) = [d for d in report.documents if d.name == INV]
    assert doc.validated and doc.skipped_review == ("document_number",)
    assert report.skipped_review == 1 and report.correct == 34
    out = tmp_path / "new" / "ocr.md"
    assert finish([BackendReport("ok", skipped="no tool"), report], out) == 1
    assert "SAFETY FAILURE" in out.read_text() and out.read_text() in capsys.readouterr().out


def test_a_wrong_value_that_goes_to_review_is_not(tmp_path):
    def blurred(lines):
        return swap("INV-2026-1107", "INV-2026-1 107")(lines)

    report = evaluate("x", Scripted({INV: blurred}))
    (doc,) = [d for d in report.documents if d.name == INV]
    assert doc.wrong == ("document_number",) and doc.unflagged == () and not doc.validated
    assert report.skipped_review == 0 and finish([report], tmp_path / "ocr.md") == 0


def test_a_wrong_value_hidden_behind_another_issue_is_reported_apart():
    report = evaluate("x", Scripted({NO_TOTAL: swap("INV-2026-1152", "INV-2026-1162")}))
    assert (report.skipped_review, report.unflagged) == (0, 1)


def test_a_quote_whose_valid_until_line_was_missed_goes_to_review():
    """A quote without a "valid until" raises `due_date:not_found`, so a missed line is seen (#71)."""
    report = evaluate("x", Scripted({QUOTE: lambda lines: [x for x in lines if "Valid" not in x]}))
    (doc,) = [d for d in report.documents if d.name == QUOTE]
    assert doc.skipped_review == () and not doc.validated and "due_date:not_found" in doc.issues


def test_an_invented_total_counts():
    report = evaluate("x", Scripted({NO_TOTAL: lambda lines: [*lines, "Total due: USD 900.00"]}))
    (doc,) = [d for d in report.documents if d.name == NO_TOTAL]
    assert doc.skipped_review == ("total",)


def test_low_confidence_keeps_a_right_value_right():
    report = evaluate("x", Scripted({EUR: 0.5}))
    assert report.correct == 35 and report.validated == 3


@pytest.mark.parametrize(
    "error", [DocumentUnreadable(Unreadable.INVALID_MODEL_OUTPUT), RuntimeError("secret")]
)
def test_a_document_without_a_result_has_nothing_right(error):
    """Not even the total that gold leaves empty."""
    report = evaluate("x", Scripted({NO_TOTAL: error}))
    assert (report.correct, report.skipped_review, report.unflagged) == (28, 0, 0)
    assert "secret" not in render_backend(report)


def test_unavailable_at_the_start_is_skipped_but_later_is_an_error():
    report = evaluate("x", Scripted({INV: OcrUnavailable("install it")}))
    assert report.skipped == "install it" and "Skipped: install it" in render_backend(report)
    wrong_then_gone = {INV: swap("1107", "1101"), SCAN: OcrUnavailable("gone")}
    report = evaluate("x", Scripted(wrong_then_gone))
    assert report.skipped is None and report.skipped_review == 1
    assert report.documents[1].issues == ("error:OcrUnavailable",)


@pytest.mark.parametrize(
    ("cost", "shown"), [(Decimal("0.001"), "$0.005000"), (Decimal(0), "$0.000000"), (None, "unknown")]
)
def test_cost_and_tokens_are_summed_and_unknown_is_never_zero(cost, shown):
    tokens = None if cost is None else 100
    report = evaluate("x", Scripted(call=ModelCall("m", 1, 10, True, tokens, tokens, cost)))
    text = render_backend(report)
    assert f"| Cost | {shown} |" in text
    assert f"| Tokens | {'unknown' if cost is None else 1000} |" in text


def test_a_backend_that_fails_every_document_does_not_pass(tmp_path):
    report = evaluate("x", Scripted({s.filename: RuntimeError() for s in SPECS}))
    text = render_backend(report)
    assert "not measured" in text and "| failed |" in text and "needs_review" not in text
    assert finish([report], tmp_path / "ocr.md") == 1


# --- which backends run -------------------------------------------------------------------------------


def reports(monkeypatch, **env):
    monkeypatch.setattr(eval_ocr, "TesseractBackend", Scripted)
    call = ModelCall("vl:7b", 1, 10, True, 100, 10, Decimal(0))
    made = Scripted(call=call)
    made.name = "vision vl:7b"
    real = eval_ocr.make_vision_backend
    # The real factory checks the settings first.
    monkeypatch.setattr(eval_ocr, "make_vision_backend", lambda s: real(s) and made)
    return eval_ocr.run(Settings.from_env(env))


def test_without_settings_only_tesseract_runs(monkeypatch):
    tesseract, ollama, openai = reports(monkeypatch)
    assert tesseract.skipped is None and tesseract.correct == 20 * len(ITEMS)
    assert ollama.skipped == "LLM_PROVIDER is not ollama" and openai.skipped == "LLM_PROVIDER is not openai"


def test_a_vision_model_needs_its_name_and_an_audit_database(monkeypatch, tmp_path):
    assert "OLLAMA_VISION_MODEL" in reports(monkeypatch, LLM_PROVIDER="ollama")[1].skipped
    env = {"LLM_PROVIDER": "ollama", "OLLAMA_VISION_MODEL": "vl:7b"}
    assert "DATABASE_URL" in reports(monkeypatch, **env)[1].skipped
    empty = f"sqlite:///{tmp_path / 'empty.db'}"
    assert "not migrated" in reports(monkeypatch, **env, DATABASE_URL=empty)[1].skipped


def test_every_vision_call_is_audited(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path / 'audit.db'}"
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    env = {"LLM_PROVIDER": "ollama", "OLLAMA_VISION_MODEL": "vl:7b", "DATABASE_URL": url}
    _, ollama, openai, cross = reports(monkeypatch, **env)
    assert ollama.backend == "Vision LLM (Ollama): vl:7b" and ollama.correct == 20 * len(ITEMS)
    assert openai.skipped == "LLM_PROVIDER is not openai"
    # Same readings, so no model call is made or audited twice.
    assert cross.backend.startswith("Cross-check: ") and cross.skipped is None
    assert (cross.skipped_review, len(cross.documents)) == (0, 20)
    with new_session(engine) as session:
        rows = audit_rows(session, "llm.call")
        assert {r.entity for r in rows} == {f"eval:ocr/{s.filename}" for s in (*SPECS, *EXTRA_SPECS)}
        assert all((r.model, r.tokens, r.payload["org_id"]) == ("vl:7b", 110, "eval") for r in rows)
    engine.dispose()


# --- a backend that did not run keeps its last results (#71) -----------------------------------


def _report(label, skipped=None):
    from app.domain.ocr_eval import BackendReport

    return BackendReport(label, skipped=skipped)


def test_a_skipped_backend_keeps_its_earlier_results_with_their_date():
    from app.domain.ocr_eval import render_report

    measured = evaluate("Vision LLM (Ollama): qwen3-vl:8b", Scripted({}))
    first = render_report([measured], date="2026-12-10")
    second = render_report(
        [_report("Vision LLM (Ollama)", "LLM_PROVIDER is not ollama")], date="2026-12-17", previous=first
    )
    assert "## Vision LLM (Ollama): qwen3-vl:8b" in second and "| Metric | Result |" in second
    assert "Not run this time (LLM_PROVIDER is not ollama). These are the results of 2026-12-10." in second
    assert "Skipped:" not in second and "on 2026-12-17" in second


def test_the_kept_date_stays_the_date_they_were_measured():
    from app.domain.ocr_eval import render_report

    first = render_report([evaluate("Vision LLM (Ollama): m", Scripted({}))], date="2026-12-10")
    skipped = [_report("Vision LLM (Ollama)", "off")]
    second = render_report(skipped, date="2026-12-15", previous=first)
    third = render_report(skipped, date="2026-12-17", previous=second)
    assert third.count("Not run this time") == 1 and "results of 2026-12-10" in third


def test_a_skipped_backend_with_no_earlier_results_is_just_skipped():
    from app.domain.ocr_eval import render_report

    text = render_report([_report("Vision LLM (OpenAI)", "no key")], date="2026-12-17", previous="# old\n")
    assert "## Vision LLM (OpenAI)\n\nSkipped: no key" in text


def test_a_backend_that_ran_is_never_replaced_by_old_text():
    from app.domain.ocr_eval import render_report

    old = render_report([evaluate("Vision LLM (Ollama): m", Scripted({}))], date="2026-12-10")
    fresh = render_report([evaluate("Vision LLM (Ollama): m", Scripted({}))], date="2026-12-17", previous=old)
    assert "Not run this time" not in fresh
