"""Step caching in the triage flow and the worker (task 2.6, ADR 0030): a fake model, no network.

On Postgres the app connects as inbox_app, under row level security."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, update

from app.cli.eval import Runner
from app.config import Settings
from app.db.models import AuditLog, DraftRecord, Message, TriageStep
from app.db.org import bind_org
from app.domain.audit_view import details
from app.domain.usage import month_bounds, total
from app.flow import graph, prompts
from app.flow.defaults import default_deps
from app.flow.state import AuditBuffer, ClaimLostError, MessageView
from app.llm.base import LLMRequest, LLMResponse
from app.mail.fake import FakeMailProvider
from app.retrieval.base import MemoryItem, Passage
from app.send import service as send
from app.services import review, triage, triage_steps
from app.services.triage import give_up, triage_message, triage_new
from app.services.triage_steps import StepStore
from app.services.usage import call_groups
from tests.factories import REVIEWER, add_contact
from tests.stubs import StaticKnowledgeBase
from tests.test_triage_flow import CLASSIFY_OK, PASSAGES, ScriptedLLM, StaticMemory, _deps
from tests.test_worker import FlakyLLM, Run

ORG = "acme"
ALL_STEPS = ["classify", "urgency", "draft"]
SENDER = "customer@example.com"


class Crash(BaseException):
    """A process that dies: no `except Exception` runs, so nothing is cleaned up."""


class Boom(RuntimeError):
    pass


def _seed(owner, number: int = 1) -> object:
    with owner() as s:
        bind_org(s, ORG)
        message = Message(
            org_id=ORG,
            provider="fake",
            provider_id=f"p-{number}",
            thread_id=f"thread-{number}",
            sender=SENDER,
            subject=f"mail-{number:02d}",
            body="My table arrived damaged.",
            received_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=number),
        )
        s.add(message)
        s.commit()
        return message.id


def _cached(factory, llm=None, **kwargs):
    llm = llm or ScriptedLLM()
    return _deps(llm, steps=StepStore(factory), **kwargs)


def _run(factory, mid, deps):
    with factory() as s:
        bind_org(s, ORG)
        return triage_message(s, mid, deps)


def _all(owner, column, *where) -> list:
    with owner() as s:
        bind_org(s, ORG)
        return list(s.scalars(select(column).where(*where)))


def _steps(owner) -> list[str]:
    return sorted(_all(owner, TriageStep.step, TriageStep.org_id == ORG))


def _audit(owner, action: str) -> list[AuditLog]:
    return _all(owner, AuditLog, AuditLog.org_id == ORG, AuditLog.action == action)


def _tasks(llm) -> list[str]:
    return [call.task for call in llm.calls]


def _fail_before_the_outcome(factory, mid, deps, error: BaseException = None) -> None:
    """A run that stores every step and dies before it stores the draft."""
    error = error or Boom("no draft write")

    def die(*args, **kwargs):
        raise error

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(triage, "_persist", die)
        with pytest.raises(type(error)):
            _run(factory, mid, deps)


def _expired(deps):
    return replace(deps, claim_lease=timedelta(0))


def test_a_clean_run_leaves_no_step_rows_and_one_llm_row_per_call(app_db):
    factory, owner = app_db
    mid, deps = _seed(owner), _cached(factory)
    result = _run(factory, mid, deps)
    assert (result.outcome, result.model_calls) == ("drafted", 3)
    assert _steps(owner) == []
    assert len(_audit(owner, "llm.call")) == 3 and not _audit(owner, "triage.step_reused")


# --- crashes ----------------------------------------------------------------------------------

# where the first run dies -> the model calls the next run makes
CRASH_POINTS = {
    "after_classify": ["urgency", "draft"],  # in the urgency call
    "after_urgency": ["draft"],  # in the retrieval
    "after_draft": [],  # in the guardrail
    "before_the_draft_write": [],
}


@pytest.mark.parametrize("error", [Boom, Crash], ids=["exception", "process_dies"])
@pytest.mark.parametrize("point", CRASH_POINTS)
def test_after_a_crash_only_the_missing_calls_run_again(app_db, monkeypatch, point, error):
    factory, owner = app_db
    mid = _seed(owner)

    def die(*args, **kwargs):
        raise error(point)

    class DiesAtUrgency(ScriptedLLM):
        def complete(self, request):
            if point == "after_classify" and request.task == "urgency":
                self.calls.append(request)
                die()
            return super().complete(request)

    first = DiesAtUrgency()
    kb = SimpleNamespace(search=die) if point == "after_urgency" else None
    with monkeypatch.context() as patch:
        if point == "after_draft":
            patch.setattr(graph, "check_draft", die)
        if point == "before_the_draft_write":
            patch.setattr(triage, "_persist", die)
        with pytest.raises(error):
            _run(factory, mid, _cached(factory, first, kb=kb))

    again = ScriptedLLM()
    result = _run(factory, mid, _expired(_cached(factory, again)))
    assert result.outcome == "drafted" and result.model_calls == len(CRASH_POINTS[point])
    assert _tasks(again) == CRASH_POINTS[point]
    # A call that died in flight had no reply; a dead process writes no row for it.
    lost = 1 if error is Crash and point == "after_classify" else 0
    assert len(_audit(owner, "llm.call")) == len(first.calls) + len(again.calls) - lost
    assert len(_audit(owner, "triage.step_reused")) == 3 - len(CRASH_POINTS[point])
    assert _steps(owner) == []


# --- one call, one row ------------------------------------------------------------------------


class LostAcknowledgement:
    """Sessions whose commit is applied, and then reported as failed."""

    def __init__(self, factory) -> None:
        self._factory = factory

    def __call__(self):
        session = self._factory()
        commit = session.commit

        def applied_then_lost():
            commit()
            raise ConnectionError("no answer to COMMIT")

        session.commit = applied_then_lost
        return session


@pytest.mark.parametrize("later", ["run_succeeds", "run_fails_later"])
@pytest.mark.parametrize("early", ["stored", "write_fails", "acknowledgement_lost"])
def test_one_model_call_is_one_llm_row(app_db, monkeypatch, early, later):
    factory, owner = app_db
    mid = _seed(owner)
    llm = ScriptedLLM()
    store = StepStore(LostAcknowledgement(factory) if early == "acknowledgement_lost" else factory)
    if early == "write_fails":

        def refuse(*args, **kwargs):
            raise ConnectionError("write failed")

        monkeypatch.setattr(triage_steps, "_upsert", refuse)
    deps = _deps(llm, steps=store)
    if later == "run_succeeds":
        assert _run(factory, mid, deps).outcome == "drafted"
    else:
        _fail_before_the_outcome(factory, mid, deps)

    rows = _audit(owner, "llm.call")
    assert sorted(r.payload["step"] for r in rows) == sorted(ALL_STEPS) == sorted(_tasks(llm))
    assert all(r.tokens == 120 for r in rows)


def test_an_invalid_attempt_and_its_retry_are_one_row_each(app_db):
    factory, owner = app_db
    mid = _seed(owner)

    class Once(ScriptedLLM):
        def complete(self, request):
            response = super().complete(request)
            if len(self.calls) == 1:
                return LLMResponse("not json", self.model, 1, 1, response.cost_usd)
            return response

    llm = Once()
    _fail_before_the_outcome(factory, mid, _cached(factory, llm))
    assert len(_audit(owner, "llm.call")) == len(llm.calls) == 4


# --- the claim --------------------------------------------------------------------------------


@pytest.mark.parametrize("during", ["classify", "draft"])
def test_a_taken_over_run_stores_no_step_and_calls_no_more_but_keeps_its_rows(app_db, during):
    factory, owner = app_db
    mid = _seed(owner)
    taken = datetime(2030, 1, 1, tzinfo=UTC)

    class TakenOver(ScriptedLLM):
        def complete(self, request):
            response = super().complete(request)
            if request.task == during:
                with owner() as s:
                    bind_org(s, ORG)
                    s.execute(update(Message).where(Message.id == mid).values(triage_claimed_at=taken))
                    s.commit()
            return response

    llm = TakenOver()
    with pytest.raises(ClaimLostError):
        _run(factory, mid, _cached(factory, llm))
    made = ALL_STEPS[: ALL_STEPS.index(during) + 1]
    assert _tasks(llm) == made
    assert _steps(owner) == sorted(made[:-1])
    assert len(_audit(owner, "llm.call")) == len(made)
    assert _all(owner, Message.triage_status, Message.id == mid) == ["processing"]  # the new owner's


@pytest.mark.parametrize("when", ["invalid_reply", "during_retrieval", "before_reused_steps"])
def test_no_model_call_follows_a_takeover(app_db, when):
    factory, owner = app_db
    mid = _seed(owner)

    def take_over():
        with owner() as s:
            bind_org(s, ORG)
            taken = datetime(2030, 1, 1, tzinfo=UTC)
            s.execute(update(Message).where(Message.id == mid).values(triage_claimed_at=taken))
            s.commit()

    class Invalid(ScriptedLLM):
        def complete(self, request):
            super().complete(request)
            take_over()
            return LLMResponse("not json", self.model, 1, 1, None)

    class Retrieval(StaticKnowledgeBase):
        def search(self, *args, **kwargs):
            take_over()
            return super().search(*args, **kwargs)

    llm = Invalid() if when == "invalid_reply" else ScriptedLLM()
    kb, store = None, StepStore(factory)
    expected = {"invalid_reply": ["classify"], "during_retrieval": ["classify", "urgency"]}.get(when, [])
    if when == "during_retrieval":
        kb = Retrieval(PASSAGES)
    if when == "before_reused_steps":
        _fail_before_the_outcome(factory, mid, _cached(factory))
        load = store.load

        def load_then_lose_the_claim(*args):
            found = load(*args)
            if args[2] == "urgency":
                take_over()
            return found

        store.load = load_then_lose_the_claim
    with pytest.raises(ClaimLostError):
        _run(factory, mid, _deps(llm, steps=store, kb=kb))
    assert _tasks(llm) == expected


@pytest.mark.parametrize("cached", [True, False], ids=["with_store", "without_store"])
@pytest.mark.parametrize("reply", ["ok", "not json"], ids=["drafted", "needs_human"])
def test_a_lost_acknowledgement_of_the_outcome_writes_no_row_twice(app_db, monkeypatch, cached, reply):
    factory, owner = app_db
    mid = _seed(owner)
    llm = ScriptedLLM(**({"classify": reply} if reply != "ok" else {}))
    persist = triage._persist

    def persist_then_lose_the_commit(session, *args):
        result = persist(session, *args)
        commit = session.commit

        def applied_then_lost():
            session.commit = commit
            commit()
            raise ConnectionError("no answer to COMMIT")

        session.commit = applied_then_lost
        return result

    monkeypatch.setattr(triage, "_persist", persist_then_lose_the_commit)
    with pytest.raises(ConnectionError):
        _run(factory, mid, _cached(factory, llm) if cached else _deps(llm))
    assert len(_audit(owner, "llm.call")) == len(llm.calls) == 3


def test_no_transaction_is_open_during_a_model_or_embedding_call(app_db):
    factory, owner = app_db
    mid = _seed(owner)
    open_during: list[bool] = []

    with factory() as session:
        bind_org(session, ORG)

        class Watching(ScriptedLLM):
            def complete(self, request):
                open_during.append(session.in_transaction())
                return super().complete(request)

        class Embedding(StaticKnowledgeBase):
            def search(self, *args, **kwargs):
                open_during.append(session.in_transaction())
                return super().search(*args, **kwargs)

        triage_message(session, mid, _cached(factory, Watching(), kb=Embedding(PASSAGES)))
    assert open_during == [False] * 4


# --- what reruns which step -------------------------------------------------------------------


def _again(factory, owner, *, llm=None, **kwargs) -> list[str]:
    """Store every step, run again with `llm` and `kwargs`, and say which calls it made."""
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory, memory=StaticMemory()))
    llm = llm or ScriptedLLM()
    kwargs.setdefault("memory", StaticMemory())
    assert _run(factory, mid, _cached(factory, llm, **kwargs)).outcome == "drafted"
    return _tasks(llm)


class OtherModel(ScriptedLLM):
    model = "scripted-2"


class OtherSettings(ScriptedLLM):
    identity = {"provider": "scripted", "reasoning_effort": "high"}


class OtherMemory:
    def recall(self, org_id, contact, k):
        return [MemoryItem("mem-1", "Prefers email", "human correction")]


OTHER_PASSAGES = (Passage("kb-damaged-orders", "Returns policy", "Damaged orders: send a photo."),)
OTHER_CATEGORY = json.dumps({"category": "quote", "confidence": 0.9, "rationale": "asks a price"})


def test_nothing_changed_means_no_call(app_db):
    assert _again(*app_db) == []


@pytest.mark.parametrize(
    "change",
    [{"llm": OtherModel()}, {"llm": OtherSettings()}, {"max_output_tokens": 900}],
    ids=["model", "settings", "output_limit"],
)
def test_a_new_model_or_setting_reruns_every_step(app_db, change):
    if "llm" in change:
        change["llm"].calls.clear()
    assert _again(*app_db, **change) == ALL_STEPS


@pytest.mark.parametrize(
    "prompt, answer, expected",
    [
        ("CLASSIFY_SYSTEM", CLASSIFY_OK, ["classify"]),
        ("CLASSIFY_SYSTEM", OTHER_CATEGORY, ALL_STEPS),  # the later prompts name the category
        ("URGENCY_SYSTEM", None, ["urgency"]),
        ("DRAFT_SYSTEM", None, ["draft"]),
    ],
)
def test_a_new_prompt_reruns_its_step_and_later_ones_only_if_they_are_sent_something_else(
    app_db, monkeypatch, prompt, answer, expected
):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    monkeypatch.setattr(prompts, prompt, getattr(prompts, prompt) + " Be brief.")
    llm = ScriptedLLM(**({"classify": answer} if answer else {}))
    _run(factory, mid, _cached(factory, llm))
    assert _tasks(llm) == expected


@pytest.mark.parametrize(
    "change",
    [{"kb": StaticKnowledgeBase(OTHER_PASSAGES)}, {"memory": OtherMemory()}],
    ids=["knowledge_base", "memory"],
)
def test_new_passages_or_memories_rerun_the_draft_only(app_db, change):
    assert _again(*app_db, **change) == ["draft"]


def test_the_guardrail_runs_again_on_a_reused_draft(app_db, monkeypatch):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    stricter = graph.check_draft
    monkeypatch.setattr(graph, "check_draft", lambda body, *a, **k: stricter(body + " 50 USD", *a, **k))
    llm = ScriptedLLM()
    _run(factory, mid, _cached(factory, llm))
    [draft] = _all(owner, DraftRecord)
    assert _tasks(llm) == [] and "amount" in draft.guardrail_flags and not draft.auto_send_allowed


@pytest.mark.parametrize("output", [{"level": "shouting"}, {"unexpected": 1}])
def test_a_tampered_row_is_a_miss_for_that_step_only(app_db, output):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    with owner() as s:
        bind_org(s, ORG)
        s.execute(update(TriageStep).where(TriageStep.step == "urgency").values(output=output))
        s.commit()
    llm = ScriptedLLM()
    assert _run(factory, mid, _cached(factory, llm)).outcome == "drafted"
    assert _tasks(llm) == ["urgency"]


# --- outcomes ---------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ALL_STEPS)
def test_needs_human_leaves_no_rows(app_db, step):
    factory, owner = app_db
    mid = _seed(owner)
    llm = ScriptedLLM(**{step: "not json"})
    assert _run(factory, mid, _cached(factory, llm)).outcome == "needs_human"
    assert _steps(owner) == []
    assert len(_audit(owner, "llm.call")) == len(llm.calls)


def test_give_up_leaves_no_rows(app_db):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    assert _steps(owner) == sorted(ALL_STEPS)  # a released message keeps its steps
    with factory() as s:
        bind_org(s, ORG)
        assert give_up(s, mid, org_id=ORG, actor="agent:triage", failures=3)
    assert _steps(owner) == []


def test_a_rerun_after_approval_and_after_send_changes_nothing(app_db):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    result = _run(factory, mid, _cached(factory))
    provider = FakeMailProvider(messages=[])
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)

    def draft():
        with owner() as s:
            bind_org(s, ORG)
            d = s.get(DraftRecord, result.draft_id)
            return d.status, d.body, d.version, d.approved_body_hash, d.send_attempts

    def rerun():
        before, calls = draft(), len(_audit(owner, "llm.call"))
        llm = ScriptedLLM()
        assert _run(factory, mid, _cached(factory, llm)).outcome == "skipped"
        with factory() as s:
            bind_org(s, ORG)
            assert triage_new(s, _cached(factory, llm), org_id=ORG) == []
        assert llm.calls == [] and draft() == before and len(_audit(owner, "llm.call")) == calls

    with factory() as s:
        bind_org(s, ORG)
        add_contact(s, org_id=ORG, email=SENDER)
        flags = s.get(DraftRecord, result.draft_id).guardrail_flags
        review.approve(
            s,
            org_id=ORG,
            draft_id=result.draft_id,
            reviewer=REVIEWER,
            expected_version=1,
            acknowledged_flags=flags,
            now=now,
        )
    rerun()
    assert provider.sent == []
    with factory() as s:
        bind_org(s, ORG)
        version = s.get(DraftRecord, result.draft_id).version
        send.send_draft(
            s,
            provider,
            org_id=ORG,
            draft_id=result.draft_id,
            reviewer=REVIEWER,
            expected_version=version,
            now=now,
        )
    rerun()
    assert len(provider.sent) == 1 and draft()[0] == "sent"


# --- audit and usage --------------------------------------------------------------------------


def test_a_reused_step_has_its_own_audit_row_and_is_not_usage(app_db):
    factory, owner = app_db
    mid = _seed(owner)
    _fail_before_the_outcome(factory, mid, _cached(factory))
    _run(factory, mid, _cached(factory))
    reused = _audit(owner, "triage.step_reused")
    assert sorted(details(r.action, r.payload)["step"] for r in reused) == sorted(ALL_STEPS)
    assert all((r.model, r.tokens, r.cost_usd) == ("scripted-1", None, None) for r in reused)
    with factory() as s:
        bind_org(s, ORG)
        now = datetime.now(UTC)
        usage = total(call_groups(s, ORG, *month_bounds(f"{now:%Y-%m}")))
    assert (usage.calls, usage.tokens, usage.unknown_cost_calls) == (3, 360, 0)


# --- where the cache is off -------------------------------------------------------------------


def test_the_demo_runs_without_the_store_and_the_one_shot_commands_with_it(app_db):
    factory, _ = app_db
    kb = StaticKnowledgeBase(PASSAGES)
    demo = Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": "x" * 32})
    assert default_deps(demo, sessions=factory, kb=kb).steps is None
    assert isinstance(default_deps(Settings.from_env({}), sessions=factory, kb=kb).steps, StepStore)


def test_the_eval_never_reads_or_writes_the_cache():
    runner = SimpleNamespace(llm=ScriptedLLM(), settings=Settings.from_env({}))
    assert Runner.deps(runner, kb=StaticKnowledgeBase(PASSAGES)).steps is None

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"the store was used: {name}")

    # Even with a store, a run that holds no claim leaves it alone.
    view = MessageView(object(), ORG, SENDER, "s", "My table arrived damaged.")
    deps = _deps(ScriptedLLM(), steps=Untouchable())
    state = graph.build_graph(deps, AuditBuffer()).invoke({"message": view})
    assert state["outcome"] == "pending_review"


# --- the worker -------------------------------------------------------------------------------


def _worker(factory, llm=None) -> Run:
    run = Run(factory, llm=llm)
    run.worker._deps = replace(run.worker._deps, steps=StepStore(factory))
    return run


def test_a_run_with_no_model_call_does_not_end_an_outage(app_db):
    factory, owner = app_db
    waiting = _seed(owner, 2)
    run = _worker(factory)
    run.llm.down = httpx.ConnectError("refused")
    run.steps(2)
    cached = _seed(owner, 1)  # older, so it is the next probe
    _fail_before_the_outcome(factory, cached, _cached(factory, FlakyLLM()))
    failures = run.worker._health.failures

    run.step()
    assert _all(owner, Message.triage_status, Message.id == cached) == ["drafted"]
    assert run.worker._health.failures == failures == 2
    assert not _audit(owner, "worker.outage_ended")

    run.llm.down = None
    run.step()
    assert _all(owner, Message.triage_status, Message.id == waiting) == ["drafted"]
    assert len(_audit(owner, "worker.outage_ended")) == 1


def test_a_run_with_no_model_call_gives_and_clears_no_strike(app_db):
    factory, owner = app_db
    cached = _seed(owner, 2)
    _fail_before_the_outcome(factory, cached, _cached(factory, FlakyLLM()))
    bad = _seed(owner, 1)
    run = _worker(factory)
    run.llm.broken = {"mail-01"}
    run.step()  # the bad message fails and is the suspect
    run.step()  # the cached one: no model call
    assert _all(owner, Message.triage_status, Message.id == cached) == ["drafted"]
    health = run.worker._health
    assert (health.failures, dict(health._strikes), health._suspect) == (1, {}, bad)

    _seed(owner, 3)
    run.step()  # a real answer
    assert dict(health._strikes) == {bad: 1} and health.failures == 0


def test_a_needs_human_with_a_real_reply_counts_as_an_answer(app_db):
    factory, owner = app_db
    _seed(owner, 1)
    run = _worker(factory)
    run.llm.down = httpx.ConnectError("refused")
    run.steps(2)
    run.llm.down, run.llm.texts["classify"] = None, "not json"
    run.step()
    assert run.worker._health.failures == 0 and len(_audit(owner, "worker.outage_ended")) == 1


def test_an_outage_in_the_middle_of_a_run_costs_only_the_missing_call(app_db):
    factory, owner = app_db
    mid = _seed(owner)

    class DropsAtTheDraft(FlakyLLM):
        def complete(self, request: LLMRequest) -> LLMResponse:
            if request.task == "draft" and not any(c.task == "draft" for c in self.calls):
                self.calls.append(request)
                raise httpx.ConnectError("refused")
            return super().complete(request)

    run = _worker(factory, DropsAtTheDraft())
    run.steps(2)
    assert _tasks(run.llm) == ["classify", "urgency", "draft", "draft"]
    assert _all(owner, Message.triage_status, Message.id == mid) == ["drafted"]
    assert len(_audit(owner, "llm.call")) == 4 and _steps(owner) == []


def test_two_workers_with_the_cache_draft_each_message_once(app_db):
    factory, owner = app_db
    with owner() as s:
        if s.get_bind().dialect.name != "postgresql":
            pytest.skip("two connections")
    ids = [_seed(owner, n) for n in range(1, 7)]
    for mid in ids[:3]:
        _fail_before_the_outcome(factory, mid, _cached(factory, FlakyLLM()))
    runs = [_worker(factory), _worker(factory)]
    threads = [threading.Thread(target=run.steps, args=(8,)) for run in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(_all(owner, DraftRecord.message_id)) == sorted(ids)
    assert sum(len(run.llm.calls) for run in runs) == 9  # only the three uncached messages
    assert _steps(owner) == []
