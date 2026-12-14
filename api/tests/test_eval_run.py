import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.cli import eval as eval_cli
from app.config import Settings
from app.db.models import AuditLog
from app.domain.eval_cases import ClassificationCase
from app.domain.eval_report import render_classification
from app.domain.eval_run import Call, Result, Spend, upsert, within_budget
from app.llm.base import LLMRateLimited, LLMResponse
from app.llm.keyword import KeywordLLM

NOW = datetime(2026, 12, 14, 12, tzinfo=UTC)
CASES = (
    ClassificationCase(
        id="q-1", subject="Price", body="A quote please", kind="plain", category="quote", urgency="normal"
    ),
    ClassificationCase(
        id="c-1", subject="Broken", body="It is damaged", kind="plain", category="complaint", urgency="high"
    ),
)


def result(backend="m", case_id="q-1", category="quote", tokens=(100, 50), **kwargs):
    call = Call(step="classify", input_tokens=tokens[0], output_tokens=tokens[1], latency_ms=1000)
    return Result(
        backend=backend,
        case_id=case_id,
        fingerprint="f",
        at=NOW,
        commit="abc",
        output={"category": category, "urgency": "normal"},
        calls=(call,),
        **kwargs,
    )


class Fake:
    """A stand-in for a rate-limited model: answers like the baseline, then refuses."""

    model = "openai/gpt-oss-20b"
    is_baseline = False

    def __init__(self, calls_allowed=100):
        self.calls, self.allowed = 0, calls_allowed

    def complete(self, request):
        self.calls += 1
        if self.calls > self.allowed:
            raise LLMRateLimited("limit")
        reply = KeywordLLM().complete(request)
        return LLMResponse(reply.text, self.model, 400, 100, None)


def runner(llm, tmp_path, sessions=None, **kwargs):
    return eval_cli.Runner(llm, Settings.from_env({}), eval_cli.Store(tmp_path), sessions, **kwargs)


def test_a_second_run_skips_finished_cases(tmp_path):
    llm = Fake()
    eval_cli.run_classification(runner(llm, tmp_path), CASES)
    eval_cli.run_classification(runner(llm, tmp_path), CASES)
    assert llm.calls == 4
    assert [r.output["category"] for r in eval_cli.Store(tmp_path).results("classification")] == [
        "complaint",
        "quote",
    ]


def test_a_changed_case_runs_again(tmp_path):
    llm = Fake()
    eval_cli.run_classification(runner(llm, tmp_path), CASES)
    changed = CASES[0].model_copy(update={"body": "Another question"})
    eval_cli.run_classification(runner(llm, tmp_path), [changed])
    assert llm.calls == 6


def test_a_refused_call_stops_the_run_and_leaves_the_case_unfinished(tmp_path, session, engine):
    from app.db.session import make_sessionmaker

    with pytest.raises(eval_cli.StopRun, match="c-1"):
        eval_cli.run_classification(runner(Fake(3), tmp_path, make_sessionmaker(engine)), CASES)
    store = eval_cli.Store(tmp_path)
    assert [r.case_id for r in store.results("classification")] == ["q-1"]
    # Every call was spent and audited, the refused one included.
    assert [s.tokens for s in store.spend()] == [500, 500, 500, eval_cli.CASE_RESERVE]
    assert len(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")).all()) == 4


def test_the_token_budget_stops_the_run_before_the_call(tmp_path):
    llm = Fake()
    with pytest.raises(eval_cli.StopRun, match="budget"):
        eval_cli.run_classification(runner(llm, tmp_path, budget=eval_cli.CASE_RESERVE + 500), CASES)
    assert llm.calls == 2


def test_only_the_last_day_counts_against_the_budget():
    spend = [Spend(at=NOW - timedelta(hours=25), tokens=900), Spend(at=NOW - timedelta(hours=1), tokens=100)]
    assert within_budget(spend, NOW, budget=200, reserve=100)
    assert not within_budget(spend, NOW, budget=200, reserve=101)


def test_a_new_result_replaces_the_old_one():
    assert upsert([result(category="other")], result()) == [result()]


def test_report_scores_accuracy_and_estimates_cost():
    results = [
        result("openai/gpt-oss-20b", "q-1", tokens=(1_000_000, 0)),
        result("openai/gpt-oss-20b", "c-1", "quote", tokens=(0, 1_000_000)),
    ]
    text = render_classification(CASES, results)
    assert "1/2 (50%)" in text
    assert "$0.5300 (estimate)" in text
    assert "| openai/gpt-oss-20b | c-1 | plain | complaint | quote |" in text


def test_the_baseline_reports_no_tokens():
    text = render_classification(CASES, [result("keyword-baseline-v1")])
    assert "none (no model)" in text and "100 in" not in text


def test_report_from_saved_results(tmp_path):
    for name in ("retrieval", "retrieval_dev"):
        (tmp_path / f"{name}.jsonl").write_text("")
    (tmp_path / "classification.jsonl").write_text("".join(c.model_dump_json() + "\n" for c in CASES))
    store = eval_cli.Store(tmp_path / "results")
    eval_cli.run_classification(runner(KeywordLLM(), tmp_path / "results"), CASES)
    text = eval_cli.write_report(tmp_path, store)
    assert "keyword-baseline-v1" in text and (tmp_path / "report.md").read_text() == text
    assert json.loads((tmp_path / "results" / "classification.json").read_text())
    assert not (tmp_path / "results" / "spend.json").exists()  # the baseline costs nothing
