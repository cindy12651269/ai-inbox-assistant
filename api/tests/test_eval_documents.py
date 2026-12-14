import json

from app.cli import eval as eval_cli
from app.cli import eval_documents
from app.config import Settings
from app.domain.eval_report import render_documents
from app.domain.ocr import OcrUnavailable
from app.llm.keyword import KeywordLLM

EVALS = eval_cli.EVALS_DIR


class Missing:
    name = "vision missing"

    def read(self, content, content_type, on_call):
        raise OcrUnavailable("not installed")


class Unreadable:
    name = "broken"

    def read(self, content, content_type, on_call):
        raise RuntimeError("boom")


def runner(tmp_path):
    return eval_cli.Runner(KeywordLLM(), Settings.from_env({}), eval_cli.Store(tmp_path), None)


def test_there_are_fifteen_cases_in_three_groups():
    assert len(eval_documents.load(EVALS)) == 15
    groups = list(eval_documents.groups(EVALS).values())
    assert groups.count("new scan") == 4 and groups.count("new text PDF") == 6


def test_a_missing_backend_saves_nothing(tmp_path):
    assert eval_documents.run_documents(runner(tmp_path), Missing(), EVALS, is_model=False) == "not installed"
    assert not eval_cli.Store(tmp_path).results("documents")


def test_a_failing_document_counts_as_wrong_and_the_report_renders(tmp_path):
    assert eval_documents.run_documents(runner(tmp_path), Unreadable(), EVALS, is_model=False) is None
    results = eval_cli.Store(tmp_path).results("documents")
    assert len(results) == 15 and all(r.output["failed"] for r in results)
    gold = json.loads((EVALS / "documents" / "gold.json").read_text())
    doc_types = {n: e["doc_type"] for n, (_, e) in eval_documents.load(EVALS).items()}
    text = render_documents(eval_documents.groups(EVALS), doc_types, results)
    assert "0/105 (0%)" in text and next(iter(gold)) in text
