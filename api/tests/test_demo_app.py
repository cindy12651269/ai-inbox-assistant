"""The public demo's endpoints (ADR 0015), on SQLite with the offline baseline. Synthetic data only."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import demo as api
from app.api.deps import get_clock, get_session, get_settings
from app.config import Settings
from app.db.models import (
    AuditLog,
    DemoSession,
    DemoUsage,
    Document,
    Extraction,
    Message,
    TriageStep,
    Usage,
)
from app.db.session import make_sessionmaker
from app.domain import billing as billing_rules
from app.domain.demo import sign_visitor
from app.flow.defaults import default_deps
from app.flow.state import FlowDeps
from app.llm.base import LLMRateLimited
from app.llm.keyword import KeywordLLM
from app.main import create_app
from app.retrieval.stub import EmptyContactMemory
from app.services import demo_app
from tests.demo_factories import NOW
from tests.stubs import DEMO_KB, StaticKnowledgeBase

SECRET = "s" * 32
SETTINGS = Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": SECRET, "DEMO_PROXY_HOPS": "1"})
EMAIL = {"subject": "Quote for cleaning", "body": "Please send a quote.  Call +1 (415) 555-0134."}


class FailingLLM(KeywordLLM):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error, self.calls = error, 0

    def complete(self, request):
        self.calls += 1
        raise self.error


class World:
    def __init__(self, engine) -> None:
        self.factory = make_sessionmaker(engine)
        self.llm = KeywordLLM()
        self.now = NOW
        self.app = create_app(SETTINGS)
        kb = demo_app.SharedKnowledgeBase(StaticKnowledgeBase(DEMO_KB))

        def session():
            with self.factory() as s:
                yield s

        self.app.dependency_overrides = {
            get_settings: lambda: SETTINGS,
            get_session: session,
            get_clock: lambda: lambda: self.now,
            api.get_demo_deps: lambda: FlowDeps(llm=self.llm, kb=kb, memory=EmptyContactMemory()),
        }

    def client(self, ip="203.0.113.1") -> TestClient:
        return TestClient(self.app, base_url="https://testserver", headers={"X-Forwarded-For": ip})

    def rows(self, model, *where):
        with self.factory() as s:
            return s.scalars(select(model).where(*where)).all()


@pytest.fixture
def world(engine):
    w = World(engine)
    with w.factory() as s:
        document = Document(
            org_id=demo_app.SHARED_ORG,
            sha256="1" * 64,
            content_type="application/pdf",
            size_bytes=4,
            content=b"%PDF",
        )
        s.add(document)
        s.flush()
        fields = [{"name": "vendor", "value": "Example Ltd", "confidence": 0.4, "page": 1}]
        s.add(
            Extraction(
                org_id=demo_app.SHARED_ORG,
                document_id=document.id,
                status="needs_review",
                doc_type="invoice",
                fields=fields,
                original_fields=fields,
                issues=[],
                ocr_engine="test",
            )
        )
        s.commit()
    return w


def submit(client, **email):
    return client.post("/demo/emails", json={**EMAIL, **email})


def test_the_demo_app_has_no_send_route_review_api_or_docs(world):
    paths = set(world.app.openapi()["paths"])
    assert "/demo/emails" in paths
    assert not [p for p in paths if "send" in p or "reconcile" in p]
    client = world.client()
    for path in (
        "/me",
        "/messages",
        "/audit",
        "/usage",
        "/drafts",
        "/extractions",
        "/kb/documents",
        "/memories",
        "/docs",
        "/openapi.json",
    ):
        assert client.get(path).status_code == 404
    upload = client.post("/kb/documents", content=b"text", headers={"X-File-Name": "faq.md"})
    assert upload.status_code == 404
    for path in ("/contacts/import/columns", "/contacts/import/preview", "/contacts/import"):
        assert client.post(path, content=b"email\na@example.com").status_code == 404
    assert not [p for p in paths if p.startswith(("/kb", "/contacts", "/messages"))]
    assert client.post("/kb/query", json={"query": "hours"}).status_code == 404
    assert client.get("/messages?q=hours").status_code == 404
    page = client.get("/")
    assert page.status_code == 200 and "default-src 'none'" in page.headers["content-security-policy"]
    assert client.get("/app.js").status_code == 200


def test_the_page_never_builds_html_from_data():
    script = (Path(api.__file__).parent / "static" / "app.js").read_text()
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "eval(" not in script


def test_review_api_is_there_without_demo_mode():
    paths = set(create_app(Settings.from_env({})).openapi()["paths"])
    assert "/drafts" in paths and "/memories" in paths and "/demo/state" not in paths and "/" not in paths


def test_submit_masks_drafts_with_citations_and_can_be_approved(world):
    client = world.client()
    response = submit(client)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=lax"))
    [email] = response.json()["emails"]
    assert "555" not in email["body"] and "*" in email["body"]
    draft = email["draft"]
    assert draft["cited_passages"]
    [stored] = world.rows(Message, Message.provider == "demo")
    assert "555" not in stored.body

    approved = client.post(
        f"/demo/drafts/{draft['id']}/approve",
        json={"expected_version": draft["version"], "acknowledged_flags": draft["guardrail_flags"]},
    )
    assert approved.status_code == 200 and approved.json()["draft"]["status"] == "approved"
    actions = {row["action"] for row in client.get("/demo/state").json()["audit"]}
    assert {"demo.email", "llm.call", "draft.create", "draft.approve"} <= actions
    [usage] = world.rows(DemoUsage)
    assert usage.tokens != SETTINGS.demo_reserve_tokens and "203.0.113.1" not in usage.ip_hash


def test_visitors_cannot_see_or_review_each_others_work(world):
    first, second = world.client(), world.client("203.0.113.2")
    draft = submit(first, subject="Only mine").json()["emails"][0]["draft"]
    state = submit(second).json()
    assert [e["subject"] for e in state["emails"]] == [EMAIL["subject"]]
    assert "Only mine" not in str(state)
    response = second.post(f"/demo/drafts/{draft['id']}/reject", json={"expected_version": 1, "reason": "x"})
    assert response.status_code == 404
    mine = first.get("/demo/state").json()["extractions"][0]
    assert second.get(f"/demo/extractions/{mine['id']}/document").status_code == 404


def test_each_visitor_gets_a_copy_of_the_samples(world):
    client = world.client()
    [shared] = client.get("/demo/state").json()["extractions"]
    assert client.get(f"/demo/extractions/{shared['id']}/document").status_code == 401
    [mine] = client.post("/demo/start", json={}).json()["extractions"]
    assert mine["id"] != shared["id"]
    assert client.get(f"/demo/extractions/{mine['id']}/document").content == b"%PDF"
    done = client.post(
        f"/demo/extractions/{mine['id']}/reject", json={"expected_version": 1, "reason": "test"}
    )
    assert done.status_code == 200
    [original] = world.rows(Extraction, Extraction.org_id == demo_app.SHARED_ORG)
    assert original.status == "needs_review"
    assert client.post("/demo/start", json={}).status_code == 200
    assert len(world.rows(DemoSession)) == 1


@pytest.mark.parametrize("cookie", ["", "demo.abc", sign_visitor("t" * 32, "demo")])
def test_a_forged_cookie_is_no_visitor(world, cookie):
    client = world.client()
    client.cookies.set(api.COOKIE, cookie)
    assert not client.get("/demo/state").json()["started"]
    body = {"expected_version": 1, "reason": "x"}
    assert client.post(f"/demo/drafts/{'0' * 32}/reject", json=body).status_code == 401


def test_an_expired_session_is_closed_and_later_deleted(world, monkeypatch):
    client = world.client()
    submit(client)
    world.now = NOW + timedelta(hours=25)
    monkeypatch.setattr(api, "_last_purge", float("-inf"))
    assert not client.get("/demo/state").json()["started"]
    assert world.rows(Message, Message.provider == "demo") == []


def test_the_hourly_limit_refuses_without_a_new_session(world):
    client = world.client()
    for minute in range(5):
        world.now = NOW + timedelta(minutes=2 * minute)
        assert submit(client).status_code == 200
    world.now = NOW + timedelta(minutes=30)
    client.cookies.clear()
    refused = submit(client)
    assert refused.status_code == 429 and "hourly limit" in refused.json()["detail"]
    assert len(world.rows(DemoSession)) == 1
    # What the visitor writes in front of the proxy's entry does not count.
    assert submit(world.client("198.51.100.9, 203.0.113.1")).status_code == 429


def test_a_provider_rate_limit_says_the_limit_is_reached_and_is_not_retried(world):
    world.llm = FailingLLM(LLMRateLimited("x"))
    client = world.client()
    response = submit(client)
    assert response.status_code == 429 and "daily limit is reached" in response.json()["detail"]
    assert world.llm.calls == 1 and "demo_visitor=" in response.headers["set-cookie"]
    assert client.get("/demo/state").json()["emails"][0]["draft"] is None


def test_a_model_failure_shows_a_clear_message_without_details(world):
    world.llm = FailingLLM(RuntimeError("secret detail"))
    response = submit(world.client())
    assert response.status_code == 502 and "secret" not in response.text
    assert [r.action for r in world.rows(AuditLog, AuditLog.action == "triage.failed")]


def test_a_failed_demo_run_stores_no_step(world):
    class FailsAtTheDraft(KeywordLLM):
        def complete(self, request):
            if request.task == "draft":
                raise RuntimeError("down")
            return super().complete(request)

    kb = demo_app.SharedKnowledgeBase(StaticKnowledgeBase(DEMO_KB))
    deps = default_deps(SETTINGS, sessions=world.factory, kb=kb)  # as the demo builds them
    world.app.dependency_overrides[api.get_demo_deps] = lambda: replace(deps, llm=FailsAtTheDraft())
    assert submit(world.client()).status_code == 502
    assert world.rows(TriageStep) == []


@pytest.mark.parametrize(
    "email, status",
    [
        ({"subject": "s" * 201}, 422),
        ({"body": "b" * 2001}, 422),
        ({"body": "   "}, 422),
        ({"body": "b" * 40_000}, 413),
    ],
)
def test_input_is_limited(world, email, status):
    assert submit(world.client(), **email).status_code == status
    assert world.rows(DemoUsage) == []


def test_session_creation_is_bounded(world, monkeypatch):
    monkeypatch.setattr(demo_app, "SESSIONS_PER_DAY", 1)
    assert world.client().post("/demo/start", json={}).status_code == 200
    assert world.client().post("/demo/start", json={}).status_code == 429


def draft_of(client, **email):
    return submit(client, **email).json()["emails"][0]["draft"]


def test_an_edit_reports_new_warnings_and_is_stored_masked(world):
    client = world.client()
    draft = draft_of(client)
    body = "We will visit on Tuesday. Call jane@example.org on +1 415 555 0134"
    edit = {
        "expected_version": draft["version"],
        "body": body,
        "acknowledged_flags": draft["guardrail_flags"],
    }
    asked = client.post(f"/demo/drafts/{draft['id']}/edit", json=edit)
    assert asked.status_code == 422
    detail = asked.json()["detail"]
    assert detail["error"] == "acknowledgement_required" and "commitment" in detail["missing"]

    done = client.post(
        f"/demo/drafts/{draft['id']}/edit", json={**edit, "acknowledged_flags": detail["flags"]}
    )
    assert done.status_code == 200
    stored = done.json()["draft"]["body"]
    assert "555" not in stored and "jane@" not in stored


def test_reasons_and_corrections_are_stored_masked(world):
    client = world.client()
    draft = draft_of(client)
    reason = {"expected_version": 1, "reason": "ask jane@example.org\u0000"}
    rejected = client.post(f"/demo/drafts/{draft['id']}/reject", json=reason)
    assert rejected.status_code == 200
    assert "jane@" not in rejected.json()["draft"]["rejection_reason"]

    [mine] = client.get("/demo/state").json()["extractions"]
    fix = {"expected_version": 1, "fields": {"vendor": "Acme, call 415-555-0134"}}
    done = client.post(f"/demo/extractions/{mine['id']}/correct", json=fix)
    stored = str(done.json())
    assert "555" not in stored


def test_downloads_are_limited_and_keep_their_own_content_policy(world, monkeypatch):
    monkeypatch.setattr(api, "MAX_DOWNLOADS", 2)
    client = world.client()
    [mine] = client.post("/demo/start", json={}).json()["extractions"]
    url = f"/demo/extractions/{mine['id']}/document"
    assert client.get(url).headers["content-security-policy"] == "sandbox"
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 429
    assert len(world.rows(AuditLog, AuditLog.action == "document.download")) == 2


def test_a_refused_new_visitor_uses_up_no_email(world, monkeypatch):
    monkeypatch.setattr(demo_app, "SESSIONS_PER_DAY", 0)
    assert submit(world.client()).status_code == 429
    assert world.rows(DemoUsage) == []


def test_another_sites_form_cannot_start_a_session(world):
    response = world.client().post("/demo/start", data={"a": "b"})
    assert response.status_code == 422 and world.rows(DemoSession) == []


def test_invisible_characters_between_spaces_do_not_hide_a_number():
    assert "555" not in demo_app.clean("415 \u200b \u200b \u200b \u200b 5550134")


def test_the_shared_org_is_not_the_command_line_default():
    assert demo_app.SHARED_ORG != Settings.from_env({}).default_org_id
    assert Settings.from_env({"DEMO_PROXY_HOPS": "0"}).demo_proxy_hops == 0


def test_a_corrected_document_number_is_kept_but_a_phone_number_there_is_not():
    assert api._clean_field("document_number", " INV-2026-0981 ") == "INV-2026-0981"
    for text in ("call 415-555-0134", "tel-2025-5550134", "INV-2026-0981 415-555-0134"):
        assert "555" not in api._clean_field("document_number", text)
    assert api._clean_field("total", "1240.00") == "1240.00"
    assert "415" not in api._clean_field("total", "4155550134")
    for amount in ("100000.00", "1,250,000.00"):
        assert api._clean_field("total", amount) == amount


@pytest.mark.parametrize(
    "text",
    [
        "+1 415\n\n\n\n555\n\n\n\n0134",
        "+1 415 \n \n \n 555 \n \n \n 0134",
        "415,555,0134",
        "415*555*0134",
        "jane@\nexample.com",
        "jane \n@ example.com",
        "Phone 415 555 0134\n@jane.doe",
        "Phone 415 555 0134\n@acme.co",
    ],
)
def test_broken_up_contact_details_are_masked(text):
    cleaned = demo_app.clean(f"Reach me: {text} thanks")
    assert "555" not in cleaned and "jane@" not in cleaned


def test_cleaning_keeps_amounts_and_paragraphs():
    text = "The total is 1,240.00.\n\nSee you @ noon."
    assert demo_app.clean(text) == text


def test_a_new_visitor_over_the_session_cap_is_refused_where_the_session_is_made(world, monkeypatch):
    """The cap is checked again inside `new_visitor`, so a count made earlier cannot be stale."""
    monkeypatch.setattr(demo_app, "SESSIONS_PER_DAY", 0)
    with world.factory() as s, pytest.raises(demo_app.NoSessionsLeft):
        demo_app.new_visitor(s, now=NOW, ttl=timedelta(hours=1))
    assert world.rows(DemoSession) == []


def test_a_visitor_is_never_capped_and_is_not_counted(world, monkeypatch):
    monkeypatch.setattr(billing_rules, "FREE_CAP", 0)
    response = submit(world.client())
    assert response.status_code == 200
    assert response.json()["emails"][0]["draft"]
    assert world.rows(Usage) == []
