import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.cli import eval as eval_cli
from app.cli.eval_pacing import PacedLLM, Pacer, RequestCapReached, retry_after
from app.config import Settings
from app.db.models import AuditLog
from app.domain.eval_cases import ClassificationCase
from app.domain.eval_report import render_classification
from app.domain.eval_run import Call, Result, Spend, upsert, within_budget
from app.domain.triage import Classification
from app.llm.base import LLMRateLimited, LLMRequest, LLMResponse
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

    identity = {"provider": "scripted"}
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
    kwargs.setdefault("pacer", Pacer(0, sleep=lambda s: None))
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
    assert [s.tokens for s in store.spend()] == [500, 500, 500]  # the refused calls used none
    # Three answered calls, the refusal that was waited out, and the one that stopped the run.
    assert len(session.scalars(select(AuditLog).where(AuditLog.action == "llm.call")).all()) == 5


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


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def refused(seconds):
    cause = RuntimeError("429")
    cause.response = type("Response", (), {"headers": {"retry-after": seconds}})()
    error = LLMRateLimited("limit")
    error.__cause__ = cause
    return error


class Refusing(Fake):
    def __init__(self, *errors):
        super().__init__()
        self.errors = list(errors)

    def complete(self, request):
        if self.errors:
            raise self.errors.pop(0)
        return super().complete(request)


REQUEST = LLMRequest(task="classify", system="s", prompt="## Email\nquote", schema=Classification)


def test_calls_are_at_least_the_interval_apart():
    clock = Clock()
    pacer = Pacer(7, sleep=clock.sleep, clock=lambda: clock.now)
    pacer.wait()
    clock.now += 2
    pacer.wait()
    clock.now += 30
    pacer.wait()
    assert clock.slept == [5]


def test_a_refusal_is_waited_out_once():
    clock, seen = Clock(), []
    pacer = Pacer(7, sleep=clock.sleep, clock=lambda: clock.now)
    PacedLLM(Refusing(refused("12")), pacer, seen.append).complete(REQUEST)
    assert clock.slept == [12] and seen == [REQUEST]


def test_a_second_refusal_is_not_waited_out():
    with pytest.raises(LLMRateLimited):
        PacedLLM(
            Refusing(refused("1"), refused("1")), Pacer(0, sleep=lambda s: None), lambda r: None
        ).complete(REQUEST)


def test_a_long_wait_is_a_stop():
    with pytest.raises(LLMRateLimited):
        PacedLLM(Refusing(refused("3600")), Pacer(0, sleep=pytest.fail), pytest.fail).complete(REQUEST)


def test_without_a_retry_after_the_wait_is_a_minute():
    assert retry_after(LLMRateLimited("x")) == 60


def test_a_run_stops_before_a_case_it_cannot_finish(tmp_path):
    llm = Fake()
    pacer = Pacer(0, sleep=lambda s: None, max_requests=3)
    run = runner(llm, tmp_path, pacer=pacer)
    with pytest.raises(eval_cli.StopRun, match="max-requests"):
        eval_cli.run_classification(run, CASES)
    assert llm.calls == 2 and eval_cli.outcome("classification", run) == "classification: 1 cases left"

    again = runner(llm, tmp_path, pacer=Pacer(0, max_requests=3))
    eval_cli.run_classification(again, CASES)
    assert llm.calls == 4
    assert eval_cli.outcome("classification", again) == f"classification COMPLETE ({llm.model})"


def test_a_retry_counts_and_cannot_pass_the_cap():
    pacer = Pacer(0, sleep=pytest.fail, max_requests=1)
    with pytest.raises(LLMRateLimited):  # no wait, and the refusal is not charged as a second call
        PacedLLM(Refusing(refused("1")), pacer, pytest.fail).complete(REQUEST)
    assert pacer.requests == 1
    with pytest.raises(RequestCapReached):
        pacer.wait()


def test_a_daily_limit_stops_with_the_wait(tmp_path):
    with pytest.raises(eval_cli.StopRun, match=r"429.*3600 s"):
        eval_cli.run_classification(runner(Refusing(refused("3600")), tmp_path), CASES)


def test_the_baseline_alone_never_says_complete(tmp_path):
    run = runner(KeywordLLM(), tmp_path)
    eval_cli.run_classification(run, CASES)
    assert "COMPLETE" not in eval_cli.outcome("classification", run)


def test_a_stopped_baseline_pass_says_what_is_left(tmp_path):
    run = runner(KeywordLLM(), tmp_path)
    run.left = 3
    assert eval_cli.outcome("citation", run).startswith("citation: 3 cases left (keyword baseline")
