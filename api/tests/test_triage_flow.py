"""Triage flow end to end on SQLite with a scripted fake LLM: no network."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import AuditLog, DraftRecord, Message
from app.flow.defaults import default_deps
from app.flow.state import MAX_LLM_ATTEMPTS, FlowDeps
from app.llm.base import LLMRequest, LLMResponse
from app.mail.fixtures import SEED_EMAILS
from app.retrieval.base import MemoryItem, Passage
from app.retrieval.stub import EmptyContactMemory
from app.services.ingest import fetch_and_store
from app.services.triage import triage_message, triage_new
from tests.conftest import new_session
from tests.stubs import DEMO_KB, StaticKnowledgeBase

CLASSIFY_OK = json.dumps({"category": "complaint", "confidence": 0.9, "rationale": "damaged item"})
URGENCY_OK = json.dumps({"level": "high", "reasons": ["damaged"]})
DRAFT_OK = json.dumps(
    {"body": "Sorry to hear that. Our team is looking into it.", "cited_passage_ids": ["kb-damaged-orders"]}
)
PASSAGES = (
    Passage("kb-damaged-orders", "Returns policy", "Damaged orders: ask for a photo."),
    Passage("kb-billing", "Accounts handbook", "Billing questions go to accounts."),
)


class ScriptedLLM:
    """Returns a fixed text per task and records every request."""

    model = "scripted-1"
    is_baseline = False
    identity = {"provider": "scripted"}

    def __init__(self, **texts: str | Exception) -> None:
        self.texts = {"classify": CLASSIFY_OK, "urgency": URGENCY_OK, "draft": DRAFT_OK, **texts}
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        out = self.texts[request.task]
        if isinstance(out, Exception):
            raise out
        return LLMResponse(out, self.model, 100, 20, Decimal("0.0012"))


class StaticMemory:
    def recall(self, org_id, contact, k):
        return [MemoryItem("mem-1", "Prefers phone calls", "human correction")]


WAITS: list[float] = []


def _deps(llm, kb=None, memory=None, **kwargs) -> FlowDeps:
    kwargs.setdefault("sleep", WAITS.append)  # a retry never really waits in a test
    return FlowDeps(
        llm=llm, kb=kb or StaticKnowledgeBase(PASSAGES), memory=memory or EmptyContactMemory(), **kwargs
    )


@pytest.fixture
def message(session) -> Message:
    m = Message(
        org_id="acme",
        provider="fake",
        provider_id="p-1",
        thread_id="t-1",
        sender="angry.customer@example.com",
        subject="Order arrived damaged",
        body="My table arrived damaged. Call me on +1 (415) 555-0134.",
        received_at=datetime(2026, 11, 6, 8, tzinfo=UTC),
    )
    session.add(m)
    session.commit()
    return m


def _audit(session) -> list[AuditLog]:
    # Rows written in one transaction can share a timestamp: tests never rely on their order.
    return list(session.scalars(select(AuditLog)))


def _drafts(session) -> list[DraftRecord]:
    return list(session.scalars(select(DraftRecord)))


def test_new_email_reaches_pending_draft_with_full_audit_trail(session, message):
    llm = ScriptedLLM()
    result = triage_message(session, message.id, _deps(llm, memory=StaticMemory()))

    assert result.outcome == "drafted"
    [draft] = _drafts(session)
    assert draft.id == result.draft_id
    assert (draft.status, draft.category, draft.urgency) == ("pending", "complaint", "high")
    assert draft.org_id == "acme" and draft.model == "scripted-1"
    assert [{k: c[k] for k in ("id", "source")} for c in draft.citations] == [
        {"id": "kb-damaged-orders", "source": "Returns policy"}
    ]
    assert draft.citations[0]["text"]  # the cited passage is snapshotted for the reviewer
    assert draft.auto_send_allowed and draft.guardrail_flags == []
    assert session.get(Message, message.id).triage_status == "drafted"
    assert [c.task for c in llm.calls] == ["classify", "urgency", "draft"]

    rows = _audit(session)
    assert Counter(r.action for r in rows) == {
        "triage.claim": 1,
        "llm.call": 3,
        "triage.retrieve": 1,
        "draft.guardrail": 1,
        "draft.create": 1,
    }
    for r in rows:
        assert r.actor == "agent:triage"
    for r in (r for r in rows if r.action == "llm.call"):
        assert (r.model, r.tokens, r.cost_usd) == ("scripted-1", 120, Decimal("0.0012"))
        assert r.latency_ms is not None and r.payload["valid"] is True
        assert r.entity == f"message:{message.id}"
    assert sorted(r.payload["step"] for r in rows if r.action == "llm.call") == [
        "classify",
        "draft",
        "urgency",
    ]
    create = next(r for r in rows if r.action == "draft.create")
    assert create.payload["draft_id"] == str(draft.id)
    assert create.payload["message_id"] == str(message.id)
    assert (create.payload["from_status"], create.payload["to_status"]) == ("processing", "drafted")
    claim = next(r for r in rows if r.action == "triage.claim")
    assert (claim.payload["from_status"], claim.payload["to_status"]) == ("new", "processing")
    retrieve = next(r for r in rows if r.action == "triage.retrieve")
    assert retrieve.payload["memory_ids"] == ["mem-1"]


def test_draft_prompt_carries_retrieved_passages_and_memory(session, message):
    llm = ScriptedLLM()
    triage_message(session, message.id, _deps(llm, memory=StaticMemory()))
    draft_prompt = llm.calls[-1].prompt
    assert "[kb-damaged-orders] (Returns policy)" in draft_prompt
    assert "Prefers phone calls (source: human correction)" in draft_prompt


@pytest.mark.parametrize(
    ("step", "bad"),
    [
        ("classify", "Sure! It's a complaint."),
        ("classify", json.dumps({"category": "spam", "confidence": 0.9, "rationale": "x"})),
        ("urgency", json.dumps({"level": "whenever"})),
        ("draft", json.dumps({"body": "  ", "cited_passage_ids": []})),
        ("draft", json.dumps({"body": "ok", "cited_passage_ids": [], "auto_send": True})),
    ],
)
def test_invalid_output_goes_to_needs_human_and_never_reaches_draft(session, message, step, bad):
    llm = ScriptedLLM(**{step: bad})
    result = triage_message(session, message.id, _deps(llm))

    assert result.outcome == "needs_human" and result.draft_id is None
    assert _drafts(session) == []
    assert session.get(Message, message.id).triage_status == "needs_human"
    tasks = [c.task for c in llm.calls]
    assert tasks[-1] == step  # the flow stopped at the failing step
    if step != "draft":
        assert "draft" not in tasks  # invalid output never reaches the draft step

    rows = _audit(session)
    failed_calls = [r for r in rows if r.action == "llm.call" and r.payload["valid"] is False]
    assert len(failed_calls) == MAX_LLM_ATTEMPTS  # tried again, then handed to a human (ADR 0019)
    [*_, failed_call] = failed_calls
    assert failed_call.payload["step"] == step
    assert "error" in failed_call.payload and "output" not in failed_call.payload
    [needs] = [r for r in rows if r.action == "triage.needs_human"]
    assert needs.payload["failed_step"] == step
    assert "validation error" in needs.payload["reason"]
    assert not any(r.action in ("draft.create", "draft.guardrail") for r in rows)


def test_validation_error_never_echoes_model_output(session, message):
    leaked = json.dumps({"category": "maria@example.com +1 415 555 0134", "confidence": 2, "rationale": ""})
    triage_message(session, message.id, _deps(ScriptedLLM(classify=leaked)))
    for row in _audit(session):
        text = json.dumps(row.payload)
        assert "maria@example.com" not in text and "555 0134" not in text


@pytest.mark.parametrize(
    ("body", "flag"),
    [
        ("We will refund you in full.", "commitment"),
        ("A new table costs $250.", "amount"),
        ("Please email maria.lopez@example.com.", "sensitive_data"),
    ],
)
def test_guardrail_flags_block_auto_send_and_are_stored_for_the_reviewer(session, message, body, flag):
    draft_text = json.dumps({"body": body, "cited_passage_ids": []})
    triage_message(session, message.id, _deps(ScriptedLLM(draft=draft_text)))

    [draft] = _drafts(session)
    assert draft.status == "pending"
    assert flag in draft.guardrail_flags and draft.guardrail_reasons
    assert draft.auto_send_allowed is False
    guard = next(r for r in _audit(session) if r.action == "draft.guardrail")
    assert flag in guard.payload["flags"] and guard.payload["auto_send_allowed"] is False


def test_citing_an_unretrieved_passage_is_flagged_and_not_stored_as_citation(session, message):
    draft_text = json.dumps({"body": "We are on it.", "cited_passage_ids": ["kb-damaged-orders", "kb-x"]})
    triage_message(session, message.id, _deps(ScriptedLLM(draft=draft_text)))
    [draft] = _drafts(session)
    assert [{k: c[k] for k in ("id", "source")} for c in draft.citations] == [
        {"id": "kb-damaged-orders", "source": "Returns policy"}
    ]
    assert draft.citations[0]["text"]  # the cited passage is snapshotted for the reviewer
    assert draft.guardrail_flags == ["unknown_citation"]
    assert not draft.auto_send_allowed


def test_audit_payloads_mask_pii_from_the_email(session, message):
    # The draft echoes the customer's phone number: it is flagged, and masked in the audit trail.
    draft_text = json.dumps({"body": "We will call +1 (415) 555-0134.", "cited_passage_ids": []})
    triage_message(session, message.id, _deps(ScriptedLLM(draft=draft_text)))
    for row in _audit(session):
        assert "555-0134" not in json.dumps(row.payload)
    [draft] = _drafts(session)
    assert "sensitive_data" in draft.guardrail_flags


def test_llm_error_rolls_back_but_keeps_audit_of_calls_made(engine, session, message):
    llm = ScriptedLLM(draft=RuntimeError("model broke"))  # not a timeout: never retried
    with pytest.raises(RuntimeError):
        triage_message(session, message.id, _deps(llm))

    with new_session(engine) as check:
        assert _drafts(check) == []
        assert check.get(Message, message.id).triage_status == "new"  # the next run retries it
        rows = _audit(check)
        calls = {r.payload["step"]: r for r in rows if r.action == "llm.call"}
        assert set(calls) == {"classify", "urgency", "draft"}  # the failed call is audited too
        draft_call = calls["draft"]
        assert draft_call.payload["valid"] is False and draft_call.payload["error"] == "RuntimeError"
        assert draft_call.model == "scripted-1" and draft_call.latency_ms is not None
        [failed] = [r for r in rows if r.action == "triage.failed"]
        assert failed.payload["error"] == "RuntimeError"
        assert failed.payload["message_id"] == str(message.id)


def test_rerun_skips_triaged_messages_and_never_duplicates_drafts(session, message):
    llm = ScriptedLLM()
    assert triage_message(session, message.id, _deps(llm)).outcome == "drafted"
    audit_rows = len(_audit(session))
    assert triage_message(session, message.id, _deps(llm)).outcome == "skipped"
    assert len(_drafts(session)) == 1
    [skip] = [r for r in _audit(session) if r.action == "triage.skipped"]
    assert (skip.payload["status"], skip.payload["reason"]) == ("drafted", "already_triaged")
    assert len(_audit(session)) == audit_rows + 1
    assert len(llm.calls) == 3


def test_unknown_message_raises(session):
    import uuid

    with pytest.raises(LookupError):
        triage_message(session, uuid.uuid4(), _deps(ScriptedLLM()))


def test_triage_new_processes_only_the_org_s_new_messages(session, fake_provider):
    since = datetime(1970, 1, 1, tzinfo=UTC)
    fetch_and_store(session, fake_provider, org_id="acme", since=since)
    fetch_and_store(session, fake_provider, org_id="other", since=since)

    results = triage_new(session, default_deps(kb=StaticKnowledgeBase()), org_id="acme")
    assert len(results) == len(SEED_EMAILS)
    assert {r.outcome for r in results} == {"drafted"}
    assert {d.org_id for d in _drafts(session)} == {"acme"}
    assert triage_new(session, default_deps(kb=StaticKnowledgeBase()), org_id="acme") == []
    statuses = session.scalars(select(Message.triage_status).where(Message.org_id == "other"))
    assert set(statuses) == {"new"}


def test_triage_new_rejects_bad_org_id(session):
    with pytest.raises(ValueError):
        triage_new(session, default_deps(kb=StaticKnowledgeBase()), org_id="Maria@example.com")


def test_keyword_baseline_on_the_demo_inbox_drafts_everything_with_citations(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=datetime(1970, 1, 1, tzinfo=UTC))
    triage_new(session, default_deps(kb=StaticKnowledgeBase(DEMO_KB)), org_id="demo")
    gold = {s.message.provider_id: s.category for s in SEED_EMAILS}
    rows = session.execute(select(DraftRecord, Message.provider_id).join(Message)).all()
    assert len(rows) == len(SEED_EMAILS)
    assert all(d.category == gold[pid] for d, pid in rows)
    assert all(d.status == "pending" for d, _ in rows)
    assert sum(bool(d.citations) for d, _ in rows) >= 10


def test_draft_citing_nothing_when_passages_were_retrieved_is_flagged(session, message):
    draft_text = json.dumps({"body": "Our team is looking into it.", "cited_passage_ids": []})
    triage_message(session, message.id, _deps(ScriptedLLM(draft=draft_text)))
    [draft] = _drafts(session)
    assert draft.citations == [] and draft.guardrail_flags == ["no_citation"]
    assert not draft.auto_send_allowed


class UnsafeIdKB:
    def search(self, org_id, query, k, *, on_call):
        return [Passage("doc-20261207", "Scan", "x"), Passage("kb-damaged-orders", "Returns policy", "y")]


class UnsafeIdMemory:
    def recall(self, org_id, contact, k):
        return [MemoryItem("Maria@Example.com", "x", "y"), MemoryItem("mem-1", "Prefers calls", "human")]


def test_unsafe_retrieved_ids_are_dropped_so_the_audit_trail_survives(session, message):
    llm = ScriptedLLM()
    result = triage_message(session, message.id, _deps(llm, kb=UnsafeIdKB(), memory=UnsafeIdMemory()))
    assert result.outcome == "drafted"
    [retrieve] = [r for r in _audit(session) if r.action == "triage.retrieve"]
    assert retrieve.payload["passage_ids"] == ["kb-damaged-orders"]
    assert retrieve.payload["memory_ids"] == ["mem-1"]
    assert retrieve.payload["dropped_unsafe_ids"] == 2
    assert "doc-20261207" not in llm.calls[-1].prompt


class FailsOnSubject(ScriptedLLM):
    def complete(self, request):
        if "Poison" in request.prompt:
            raise RuntimeError("always breaks")
        return super().complete(request)


def test_one_failing_message_does_not_block_the_rest_of_the_org(session):
    for i, subject in enumerate(["Poison pill", "Damaged table", "Damaged chair"]):
        session.add(
            Message(
                org_id="acme",
                provider="fake",
                provider_id=f"p-{i}",
                thread_id=f"t-{i}",
                sender="c@example.com",
                subject=subject,
                body="It arrived damaged.",
                received_at=datetime(2026, 11, 1 + i, tzinfo=UTC),
            )
        )
    session.commit()

    results = triage_new(session, _deps(FailsOnSubject()), org_id="acme")
    assert [r.outcome for r in results] == ["failed", "drafted", "drafted"]
    assert len(_drafts(session)) == 2
    assert [r.action for r in _audit(session)].count("triage.failed") == 1
    # The failed one stays new and is tried (first) again next time, without blocking anything.
    again = triage_new(session, _deps(FailsOnSubject()), org_id="acme")
    assert [r.outcome for r in again] == ["failed"]


# --- #60: claim before triage ---------------------------------------------------------------


class CountingLLM(ScriptedLLM):
    """Thread-safe call counter; the first call waits a little so the other run overlaps it."""

    def __init__(self, **texts):
        import threading

        super().__init__(**texts)
        self._lock = threading.Lock()

    def complete(self, request):
        import time

        with self._lock:
            first = not self.calls
            self.calls.append(request)
        if first:
            time.sleep(0.05)
        out = self.texts[request.task]
        return LLMResponse(out, self.model, 100, 20, Decimal("0.0012"))


def _add_message(session, i: int = 1, **fields) -> Message:
    m = Message(
        org_id="acme",
        provider="fake",
        provider_id=f"p-{i}",
        thread_id=f"t-{i}",
        sender="c@example.com",
        subject="Order arrived damaged",
        body="My table arrived damaged.",
        received_at=datetime(2026, 11, i, 8, tzinfo=UTC),
        **fields,
    )
    session.add(m)
    session.commit()
    return m


@pytest.fixture
def file_engine(tmp_path):
    from app.db.base import Base
    from tests.conftest import _sqlite_engine

    engine = _sqlite_engine(f"sqlite+pysqlite:///{tmp_path / 'race.db'}", begin="BEGIN IMMEDIATE")
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.mark.parametrize("round_", range(5))
def test_concurrent_runs_on_one_message_call_the_llm_only_once(file_engine, round_):
    import threading

    with new_session(file_engine) as setup:
        mid = _add_message(setup).id
    llm = CountingLLM()
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def run():
        try:
            with new_session(file_engine) as s:
                barrier.wait()
                outcomes.append(triage_message(s, mid, _deps(llm)).outcome)
        except BaseException as exc:  # surfaced below: a thread's error must fail the test
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == []
    assert sorted(outcomes) == ["drafted", "skipped"]
    assert [c.task for c in llm.calls] == ["classify", "urgency", "draft"]  # one run's calls only
    with new_session(file_engine) as check:
        assert len(_drafts(check)) == 1
        assert check.get(Message, mid).triage_status == "drafted"
        actions = Counter(r.action for r in _audit(check))
        assert (actions["triage.claim"], actions["triage.skipped"], actions["llm.call"]) == (1, 1, 3)
        [skip] = [r for r in _audit(check) if r.action == "triage.skipped"]
        assert skip.payload["reason"] in {"already_claimed", "already_triaged"}


def test_message_claimed_by_another_run_is_skipped_with_an_audit_row_and_no_llm_call(session):
    from app.services.triage import _now

    m = _add_message(session, triage_status="processing", triage_claimed_at=_now())
    llm = ScriptedLLM()
    assert triage_message(session, m.id, _deps(llm)).outcome == "skipped"
    assert llm.calls == [] and _drafts(session) == []
    [skip] = _audit(session)
    assert skip.action == "triage.skipped"
    assert (skip.payload["status"], skip.payload["reason"]) == ("processing", "already_claimed")
    assert session.get(Message, m.id).triage_status == "processing"  # the other run still owns it


def test_claim_left_by_a_crashed_run_is_taken_over_after_the_lease(session):
    from app.services.triage import _now

    lease = _deps(ScriptedLLM()).claim_lease

    fresh = _add_message(session, 1, triage_status="processing", triage_claimed_at=_now())
    stale = _add_message(
        session, 2, triage_status="processing", triage_claimed_at=_now() - lease - timedelta(seconds=1)
    )
    results = triage_new(session, _deps(ScriptedLLM()), org_id="acme")

    assert [(r.message_id, r.outcome) for r in results] == [(stale.id, "drafted")]
    assert session.get(Message, fresh.id).triage_status == "processing"
    assert session.get(Message, stale.id).triage_status == "drafted"
    [claim] = [r for r in _audit(session) if r.action == "triage.claim"]
    assert claim.payload["from_status"] == "processing" and claim.payload["stale_claim_taken_over"] is True


def test_failed_run_releases_its_claim_so_the_next_run_retries(engine, session, message):
    with pytest.raises(RuntimeError):
        triage_message(session, message.id, _deps(ScriptedLLM(urgency=RuntimeError("broken"))))
    with new_session(engine) as check:
        m = check.get(Message, message.id)
        assert (m.triage_status, m.triage_claimed_at) == ("new", None)
        [failed] = [r for r in _audit(check) if r.action == "triage.failed"]
        assert (failed.payload["from_status"], failed.payload["to_status"]) == ("processing", "new")
    assert triage_message(session, message.id, _deps(ScriptedLLM())).outcome == "drafted"


def test_run_whose_claim_was_taken_over_stores_nothing_and_leaves_the_new_owner_alone(file_engine):
    from app.services.triage import ClaimLostError, _now

    with new_session(file_engine) as setup:
        mid = _add_message(setup).id
    new_claim = _now() + timedelta(minutes=11)

    class TakenOverDuringDraft(ScriptedLLM):
        def complete(self, request):
            if request.task == "draft":  # another run takes the message over meanwhile
                with new_session(file_engine) as other:
                    other.get(Message, mid).triage_claimed_at = new_claim
                    other.commit()
            return super().complete(request)

    with new_session(file_engine) as session, pytest.raises(ClaimLostError):
        triage_message(session, mid, _deps(TakenOverDuringDraft()))
    with new_session(file_engine) as check:
        m = check.get(Message, mid)
        assert m.triage_status == "processing"  # still the new owner's
        assert m.triage_claimed_at.replace(tzinfo=UTC) == new_claim
        assert _drafts(check) == []
        [failed] = [r for r in _audit(check) if r.action == "triage.failed"]
        assert failed.payload["error"] == "ClaimLostError" and failed.payload["to_status"] is None


def test_cli_reports_a_config_error_in_one_line():
    from app.cli.triage import deps_or_exit
    from app.config import Settings

    with pytest.raises(SystemExit) as exit_:
        deps_or_exit(Settings.from_env({"OLLAMA_MODEL": "llama-secret"}), sessionmaker())
    assert str(exit_.value).startswith("error: OLLAMA_MODEL is set but LLM_PROVIDER is not")
    assert "llama-secret" not in str(exit_.value)


def test_claim_is_atomic_even_when_both_runs_saw_the_message_as_new(file_engine):
    """Both sessions load the message as `new` first, then race the claim itself: only the
    conditional UPDATE can tell them apart, so a check-then-act claim would fail this test."""
    import threading

    from app.services.triage import _claim, _now

    with new_session(file_engine) as setup:
        mid = _add_message(setup).id
    sessions = [new_session(file_engine) for _ in range(2)]
    loaded = []
    for s in sessions:
        m = s.get(Message, mid)
        s.commit()  # ends the read; expire_on_commit=False keeps the stale "new" in memory
        assert m.triage_status == "new"
        loaded.append(m)

    barrier = threading.Barrier(2)
    won: list[str] = []

    def race(s, m):
        barrier.wait()
        won.append(_claim(s, m, _now(), _deps(ScriptedLLM())))

    threads = [threading.Thread(target=race, args=pair) for pair in zip(sessions, loaded, strict=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    for s in sessions:
        s.close()

    assert sorted(won) == ["claimed", "lost"]
    with new_session(file_engine) as check:
        assert [r.action for r in _audit(check)] == ["triage.claim"]


def test_claim_lease_grows_with_the_llm_timeout():
    from app.config import Settings
    from app.flow.state import LLM_CALLS_PER_RUN, MAX_LLM_ATTEMPTS, MIN_CLAIM_LEASE, claim_lease_for

    assert claim_lease_for(60, attempts=1) == MIN_CLAIM_LEASE
    for timeout in (60, 300, 900):
        # Twice the worst case of one run, retries included, so a slow live run is never taken over.
        worst = 2 * LLM_CALLS_PER_RUN * MAX_LLM_ATTEMPTS * timeout
        assert claim_lease_for(timeout) >= timedelta(seconds=worst)
    deps = default_deps(Settings.from_env({"LLM_TIMEOUT_SECONDS": "300"}), kb=StaticKnowledgeBase())
    assert deps.claim_lease == claim_lease_for(300) > MIN_CLAIM_LEASE


def test_slow_live_run_is_not_taken_over_under_a_long_timeout(session):
    from app.flow.state import claim_lease_for
    from app.services.triage import _now

    # 11 minutes into a run with LLM_TIMEOUT_SECONDS=300: a fixed 10-minute lease would take it.
    m = _add_message(session, triage_status="processing", triage_claimed_at=_now() - timedelta(minutes=11))
    deps = FlowDeps(
        llm=ScriptedLLM(),
        kb=StaticKnowledgeBase(PASSAGES),
        memory=EmptyContactMemory(),
        claim_lease=claim_lease_for(300),
    )
    assert triage_new(session, deps, org_id="acme") == []
    assert triage_message(session, m.id, deps).outcome == "skipped"
    assert deps.llm.calls == []


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("processing", "already_claimed"),
        ("drafted", "already_triaged"),
        ("needs_human", "already_triaged"),
        ("new", "lost_claim_race"),
    ],
)
def test_skip_reason_matches_the_status_seen_after_the_claim(status, reason):
    from app.services.triage import _skip_reason

    assert _skip_reason(status) == reason


class FailingRecord:
    """Make `record` raise for buffered entries of one action, to break the full cleanup."""

    def __init__(self, action):
        from app.services import triage as svc

        self.action, self.real = action, svc.record

    def __call__(self, session, **kwargs):
        if kwargs.get("action") == self.action:
            raise ValueError("unwritable audit entry")
        return self.real(session, **kwargs)


def test_unwritable_audit_entry_still_releases_the_claim_and_records_the_failure(file_engine, monkeypatch):
    from app.services import triage as svc

    with new_session(file_engine) as setup:
        mid = _add_message(setup).id
    monkeypatch.setattr(svc, "record", FailingRecord("triage.retrieve"))
    with new_session(file_engine) as session, pytest.raises(ValueError) as info:
        triage_message(session, mid, _deps(ScriptedLLM()))
    assert any("audit write of triage.failed" in n for n in info.value.__notes__)
    with new_session(file_engine) as check:
        m = check.get(Message, mid)
        assert (m.triage_status, m.triage_claimed_at) == ("new", None)  # not stuck until the lease
        assert _drafts(check) == []
        [failed] = [r for r in _audit(check) if r.action == "triage.failed"]
        assert failed.payload["audit_incomplete"] is True and failed.payload["to_status"] == "new"
        assert failed.payload["audit_entries_dropped"] == 1  # only the unwritable entry
        assert Counter(r.action for r in _audit(check))["llm.call"] == 3  # billed calls kept


# --- retries and the fallback to a human (task 1.11, ADR 0019) ---------------------------------


class Flaky(ScriptedLLM):
    """Fails the first `n` calls of one step, then answers."""

    def __init__(self, step: str, failures: list[str | Exception], **texts):
        super().__init__(**texts)
        self.step, self.failures = step, list(failures)

    def complete(self, request):
        if request.task == self.step and self.failures:
            self.calls.append(request)
            out = self.failures.pop(0)
            if isinstance(out, Exception):
                raise out
            return LLMResponse(out, self.model, 10, 2, Decimal("0.0001"))
        return super().complete(request)


def _llm_calls(session, step):
    return [r for r in _audit(session) if r.action == "llm.call" and r.payload["step"] == step]


def test_a_timeout_is_retried_and_the_run_still_drafts(session, message):
    WAITS.clear()
    llm = Flaky("urgency", [TimeoutError("slow")])
    result = triage_message(session, message.id, _deps(llm))
    assert result.outcome == "drafted"
    first, second = _llm_calls(session, "urgency")
    assert (first.payload["attempt"], first.payload["valid"], first.payload["will_retry"]) == (1, False, True)
    assert first.payload["error"] == "TimeoutError"
    assert (second.payload["attempt"], second.payload["valid"]) == (2, True)
    assert WAITS == [1.0]
    assert not [r for r in _audit(session) if r.action == "triage.fallback"]


def test_invalid_json_is_retried_with_a_growing_wait(session, message):
    WAITS.clear()
    llm = Flaky("classify", ["not json", '{"category": "spam"}'])
    assert triage_message(session, message.id, _deps(llm)).outcome == "drafted"
    assert [c.payload["valid"] for c in _llm_calls(session, "classify")] == [False, False, True]
    assert WAITS == [1.0, 2.0]


@pytest.mark.parametrize("failure", [TimeoutError("slow"), "not json"])
def test_when_the_retries_run_out_a_human_takes_the_item_and_no_draft_is_made(session, message, failure):
    llm = Flaky("draft", [failure] * MAX_LLM_ATTEMPTS)
    result = triage_message(session, message.id, _deps(llm))
    assert result.outcome == "needs_human" and result.draft_id is None
    assert _drafts(session) == []
    assert session.get(Message, message.id).triage_status == "needs_human"
    rows = _audit(session)
    assert len(_llm_calls(session, "draft")) == MAX_LLM_ATTEMPTS
    [fallback] = [r for r in rows if r.action == "triage.fallback"]
    assert fallback.payload["attempts"] == MAX_LLM_ATTEMPTS and fallback.payload["step"] == "draft"
    [needs] = [r for r in rows if r.action == "triage.needs_human"]
    assert needs.payload["failed_step"] == "draft"
    # Nothing was sent or approved: a retry only repeats the model call.
    assert not any(r.action.startswith(("send.", "draft.approve")) for r in rows)


def test_a_rate_limit_or_a_bug_is_not_retried(session, message):
    from app.llm.base import LLMRateLimited

    llm = Flaky("classify", [LLMRateLimited("limit")] * 3)
    with pytest.raises(LLMRateLimited):
        triage_message(session, message.id, _deps(llm))
    assert len(llm.calls) == 1


def test_one_attempt_means_no_retry_and_no_fallback_row(session, message):
    llm = Flaky("classify", ["not json"] * 3)
    result = triage_message(session, message.id, _deps(llm, llm_max_attempts=1))
    assert result.outcome == "needs_human" and len(llm.calls) == 1
    assert not [r for r in _audit(session) if r.action == "triage.fallback"]


class UnreadableKB:
    """A knowledge base embedded with another model: it says so before anything is searched."""

    def check_ready(self, org_id):
        from app.retrieval.postgres import KnowledgeBaseError

        raise KnowledgeBaseError("the knowledge base was embedded with another model; ingest its files again")

    def search(self, *args, **kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("searched an unreadable knowledge base")


def test_an_unreadable_knowledge_base_stops_triage_before_any_llm_call(session, message):
    from app.retrieval.postgres import KnowledgeBaseError

    llm = ScriptedLLM()
    deps = _deps(llm, kb=UnreadableKB())
    with pytest.raises(KnowledgeBaseError, match="another model"):
        triage_new(session, deps, org_id="acme")
    with pytest.raises(KnowledgeBaseError):
        triage_message(session, message.id, deps)
    assert llm.calls == []  # nothing billed, nothing claimed
    session.expire_all()
    assert session.get(Message, message.id).triage_status == "new"
    assert _audit(session) == []


def test_an_unverified_form_sender_gets_no_contact_memory(session, message):
    message.source = "form"
    session.commit()
    triage_message(session, message.id, _deps(ScriptedLLM(), memory=StaticMemory()))
    [retrieve] = [r for r in _audit(session) if r.action == "triage.retrieve"]
    assert retrieve.payload["memory_ids"] == []
