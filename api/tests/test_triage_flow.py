"""Triage flow end to end on SQLite with a scripted fake LLM: no network."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import AuditLog, DraftRecord, Message
from app.flow.defaults import default_deps
from app.flow.state import FlowDeps
from app.llm.base import LLMRequest, LLMResponse
from app.mail.fixtures import SEED_EMAILS
from app.retrieval.base import MemoryItem, Passage
from app.retrieval.stub import EmptyContactMemory, StaticKnowledgeBase
from app.services.ingest import fetch_and_store
from app.services.triage import triage_message, triage_new
from tests.conftest import new_session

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


def _deps(llm, kb=None, memory=None) -> FlowDeps:
    return FlowDeps(llm=llm, kb=kb or StaticKnowledgeBase(PASSAGES), memory=memory or EmptyContactMemory())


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
    assert draft.citations == [{"id": "kb-damaged-orders", "source": "Returns policy"}]
    assert draft.auto_send_allowed and draft.guardrail_flags == []
    assert session.get(Message, message.id).triage_status == "drafted"
    assert [c.task for c in llm.calls] == ["classify", "urgency", "draft"]

    rows = _audit(session)
    assert Counter(r.action for r in rows) == {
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
    assert (create.payload["from_status"], create.payload["to_status"]) == ("new", "drafted")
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
    [failed_call] = [r for r in rows if r.action == "llm.call" and r.payload["valid"] is False]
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
    assert draft.citations == [{"id": "kb-damaged-orders", "source": "Returns policy"}]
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
    llm = ScriptedLLM(draft=TimeoutError("model timed out"))
    with pytest.raises(TimeoutError):
        triage_message(session, message.id, _deps(llm))

    with new_session(engine) as check:
        assert _drafts(check) == []
        assert check.get(Message, message.id).triage_status == "new"  # the next run retries it
        rows = _audit(check)
        calls = {r.payload["step"]: r for r in rows if r.action == "llm.call"}
        assert set(calls) == {"classify", "urgency", "draft"}  # the failed call is audited too
        draft_call = calls["draft"]
        assert draft_call.payload["valid"] is False and draft_call.payload["error"] == "TimeoutError"
        assert draft_call.model == "scripted-1" and draft_call.latency_ms is not None
        [failed] = [r for r in rows if r.action == "triage.failed"]
        assert failed.payload["error"] == "TimeoutError"
        assert failed.payload["message_id"] == str(message.id)


def test_rerun_skips_triaged_messages_and_never_duplicates_drafts(session, message):
    llm = ScriptedLLM()
    assert triage_message(session, message.id, _deps(llm)).outcome == "drafted"
    audit_rows = len(_audit(session))
    assert triage_message(session, message.id, _deps(llm)).outcome == "skipped"
    assert len(_drafts(session)) == 1
    assert len(_audit(session)) == audit_rows
    assert len(llm.calls) == 3


def test_unknown_message_raises(session):
    import uuid

    with pytest.raises(LookupError):
        triage_message(session, uuid.uuid4(), _deps(ScriptedLLM()))


def test_triage_new_processes_only_the_org_s_new_messages(session, fake_provider):
    since = datetime(1970, 1, 1, tzinfo=UTC)
    fetch_and_store(session, fake_provider, org_id="acme", since=since)
    fetch_and_store(session, fake_provider, org_id="other", since=since)

    results = triage_new(session, default_deps(), org_id="acme")
    assert len(results) == len(SEED_EMAILS)
    assert {r.outcome for r in results} == {"drafted"}
    assert {d.org_id for d in _drafts(session)} == {"acme"}
    assert triage_new(session, default_deps(), org_id="acme") == []
    statuses = session.scalars(select(Message.triage_status).where(Message.org_id == "other"))
    assert set(statuses) == {"new"}


def test_triage_new_rejects_bad_org_id(session):
    with pytest.raises(ValueError):
        triage_new(session, default_deps(), org_id="Maria@example.com")


def test_keyword_baseline_on_the_demo_inbox_drafts_everything_with_citations(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=datetime(1970, 1, 1, tzinfo=UTC))
    triage_new(session, default_deps(), org_id="demo")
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
    def search(self, org_id, query, k):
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
            raise TimeoutError("always times out")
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
