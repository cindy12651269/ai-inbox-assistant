"""Review API over HTTP: identity, org isolation, pagination, review and send endpoints."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.api import deps  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db.session import make_sessionmaker  # noqa: E402
from app.domain.sending import reply_subject  # noqa: E402
from app.mail.fake import FakeMailProvider  # noqa: E402
from app.main import app  # noqa: E402
from tests.factories import NOW, ORG, OTHER_ORG, SENDER, add_draft, audit_rows, reload  # noqa: E402
from tests.signin import ANA, BEN, SUPABASE, Keys, add_test_members, bearer  # noqa: E402

H = bearer(ANA)  # a member of ORG
H_OTHER = bearer(BEN)  # a member of OTHER_ORG
BASE_ENV = {"SUPABASE_URL": SUPABASE, "APP_ENV": "development", "SEND_LEASE_SECONDS": "600"}
BASE_SETTINGS = Settings.from_env(BASE_ENV)
# The headers the review API once took as identity: now they are only ignored.
OLD_HEADERS = {"X-Dev-Reviewer": "ana", "X-Dev-Org": ORG}
BAD_HEADERS = [
    {},
    OLD_HEADERS,
    {"Authorization": "Bearer not-a-token"},
    {"Authorization": "Basic abc"},
    bearer(ANA, exp=1),
    bearer(ANA, aud="anon"),
]
ANY_ENV = [{}, {"APP_ENV": "development"}, {"APP_ENV": "production"}]


@pytest.fixture
def provider():
    return FakeMailProvider(messages=[], clock=lambda: NOW)


@pytest.fixture
def settings_box():
    return {"settings": BASE_SETTINGS}


@pytest.fixture
def client(engine, provider, settings_box):
    factory = make_sessionmaker(engine)
    verifier = Keys().verifier()
    add_test_members(engine)

    def session_dep():
        with factory() as s:
            yield s

    app.dependency_overrides = {
        deps.get_session: session_dep,
        deps.get_provider: lambda: provider,
        deps.get_clock: lambda: lambda: NOW,
        deps.get_settings: lambda: settings_box["settings"],
        deps.get_verifier: lambda: verifier,
    }
    yield TestClient(app)
    app.dependency_overrides = {}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


# --- identity -------------------------------------------------------------------------------


ENDPOINTS = [
    ("get", "/drafts", None),
    ("get", "/drafts/{id}", None),
    ("post", "/drafts/{id}/approve", {"expected_version": 1}),
    ("post", "/drafts/{id}/edit", {"expected_version": 1, "body": "x"}),
    ("post", "/drafts/{id}/reject", {"expected_version": 1, "reason": "no"}),
    ("post", "/drafts/{id}/send", {"expected_version": 1}),
    ("post", "/drafts/{id}/cancel-send", {"request_id": "e2e0a11c-0000-4000-8000-00000000000a"}),
    ("post", "/drafts/{id}/reconcile", None),
    ("post", "/drafts/{id}/resolve-send", {"expected_version": 1, "outcome": "sent"}),
]


def _call(client, method, path, body, draft_id, headers):
    url = path.format(id=draft_id)
    return getattr(client, method)(url, headers=headers, **({"json": body} if body is not None else {}))


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
@pytest.mark.parametrize("headers", BAD_HEADERS)
def test_without_a_valid_token_it_is_401(client, session, method, path, body, headers):
    draft = add_draft(session)
    assert _call(client, method, path, body, draft.id, headers).status_code == 401
    assert reload(session, draft.id).status == "pending"


@pytest.mark.parametrize("env", ANY_ENV)
def test_the_old_headers_are_401_in_every_environment(client, session, settings_box, env):
    settings_box["settings"] = Settings.from_env({"SUPABASE_URL": SUPABASE, **env})
    assert client.get("/drafts", headers=OLD_HEADERS).status_code == 401


# --- org isolation --------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS[1:])
def test_other_org_gets_404_on_every_draft_endpoint(client, session, provider, method, path, body):
    draft = add_draft(session)
    assert _call(client, method, path, body, draft.id, H_OTHER).status_code == 404
    d = reload(session, draft.id)
    assert (d.status, d.version) == ("pending", 1) and provider.sent == []


def test_list_is_org_scoped_filtered_and_paginated(client, session):
    mine = [add_draft(session, created_at=NOW + timedelta(minutes=i)) for i in range(5)]
    add_draft(session, org_id=OTHER_ORG)
    add_draft(session, status="rejected", created_at=NOW + timedelta(minutes=9))

    seen, cursor = [], None
    while True:
        r = client.get(
            "/drafts",
            headers=H,
            params={"status": "pending", "limit": 2, **({"cursor": cursor} if cursor else {})},
        )
        assert r.status_code == 200
        page = r.json()
        seen += [i["id"] for i in page["items"]]
        assert all(i["status"] == "pending" for i in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [str(d.id) for d in mine]

    other = client.get("/drafts", headers=H_OTHER).json()["items"]
    assert len(other) == 1 and other[0]["id"] not in seen


def test_list_rejects_bad_params(client):
    assert client.get("/drafts", headers=H, params={"status": "bogus"}).status_code == 422
    assert client.get("/drafts", headers=H, params={"limit": 101}).status_code == 422
    assert client.get("/drafts", headers=H, params={"cursor": "%%%"}).status_code == 422


# --- review ---------------------------------------------------------------------------------


def test_get_returns_message_flags_and_cited_passages(client, session):
    draft = add_draft(session, flags=["amount"])
    body = client.get(f"/drafts/{draft.id}", headers=H).json()
    assert body["message"]["sender"] == SENDER and body["message"]["subject"]
    assert body["guardrail_flags"] == ["amount"] and body["guardrail_reasons"]
    assert body["cited_passages"] == [{"id": "kb-1", "source": "kb/faq.md", "text": "Orders ship in 3 days."}]
    assert body["version"] == 1
    assert body["reply_subject"] == reply_subject(body["message"]["subject"])


def test_approve_requires_acknowledging_flags(client, session):
    draft = add_draft(session, flags=["amount"])
    r = client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    assert r.status_code == 422 and r.json()["detail"]["missing"] == ["amount"]
    r = client.post(
        f"/drafts/{draft.id}/approve",
        headers=H,
        json={"expected_version": 1, "acknowledged_flags": ["amount"]},
    )
    assert r.status_code == 200 and r.json()["draft"]["status"] == "approved"
    assert r.json()["draft"]["flag_acks"][0]["by"] == f"reviewer:{ANA}"


def test_via_mcp_is_a_word_in_the_audit_row_and_changes_nothing_else(client, session):
    from app.domain.audit_view import details

    plain, mcp, flagged = (add_draft(session, flags=f).id for f in ((), (), ("price",)))
    session.rollback()  # one connection for the test and the app: no transaction may be open

    def approve(draft_id, **extra) -> int:
        body = {"expected_version": 1, **extra}
        return client.post(f"/drafts/{draft_id}/approve", json=body, headers=H).status_code

    assert approve(plain) == 200 == approve(mcp, via="mcp")
    # No permission: the flags still need acknowledging. And no other word is taken.
    assert approve(flagged, via="mcp") == 422 == approve(flagged, via="web", acknowledged_flags=["price"])
    assert reload(session, flagged).status == "pending"
    rows = {r.entity: r for r in audit_rows(session, "draft.approve")}
    first, second = rows[f"draft:{plain}"], rows[f"draft:{mcp}"]
    assert "via" not in first.payload and second.payload["via"] == "mcp"
    assert first.actor == second.actor
    assert details("draft.approve", second.payload)["via"] == "mcp"


def test_via_extension_is_allowed_on_approve_and_edit_and_gives_no_permission(client, session):
    from app.domain.audit_view import details

    approved, edited, plain, flagged = (add_draft(session, flags=f).id for f in ((), (), (), ("price",)))
    session.rollback()

    def post(draft_id, action, **extra) -> int:
        body = {"expected_version": 1, **({"body": "Hello again."} if action == "edit" else {}), **extra}
        return client.post(f"/drafts/{draft_id}/{action}", json=body, headers=H).status_code

    assert post(approved, "approve", via="extension") == 200 == post(edited, "edit", via="extension")
    assert post(plain, "edit") == 200
    assert post(flagged, "approve", via="extension") == 422
    assert post(flagged, "edit", via="extension", body="We refund you $900.") == 422
    for other in ("web", "", "Extension", "extension "):
        assert post(flagged, "edit", via=other, body="Hello.") == 422, other
    assert (
        client.post(
            f"/drafts/{flagged}/reject",
            headers=H,
            json={"expected_version": 1, "reason": "no", "via": "extension"},
        ).status_code
        == 422
    )
    assert reload(session, flagged).status == "pending"
    edits = {r.entity: r for r in audit_rows(session, "draft.edit")}
    assert "via" not in edits[f"draft:{plain}"].payload
    for row in (edits[f"draft:{edited}"], *audit_rows(session, "draft.approve")):
        assert row.payload["via"] == "extension" == details(row.action, row.payload)["via"]


def test_repeated_approve_and_stale_version(client, session):
    draft = add_draft(session)
    url = f"/drafts/{draft.id}/approve"
    assert client.post(url, headers=H, json={"expected_version": 1}).json()["changed"] is True
    assert client.post(url, headers=H, json={"expected_version": 1}).json()["changed"] is False
    other = add_draft(session)
    assert (
        client.post(f"/drafts/{other.id}/approve", headers=H, json={"expected_version": 3}).status_code == 409
    )


def test_edit_reports_new_flags_then_accepts_acks(client, session):
    draft = add_draft(session)
    url = f"/drafts/{draft.id}/edit"
    r = client.post(url, headers=H, json={"expected_version": 1, "body": "We will refund $250 tomorrow."})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert {"amount", "commitment"} <= set(detail["new_flags"])
    r = client.post(
        url,
        headers=H,
        json={
            "expected_version": 1,
            "body": "We will refund $250 tomorrow.",
            "acknowledged_flags": detail["flags"],
        },
    )
    assert r.status_code == 200 and r.json()["draft"]["status"] == "edited"
    assert r.json()["draft"]["original_body"] != r.json()["draft"]["body"]


def test_edit_body_is_capped(client, session):
    draft = add_draft(session)
    r = client.post(f"/drafts/{draft.id}/edit", headers=H, json={"expected_version": 1, "body": "x" * 5001})
    assert r.status_code == 422


def test_reject_then_send_is_409(client, session, provider):
    draft = add_draft(session)
    r = client.post(f"/drafts/{draft.id}/reject", headers=H, json={"expected_version": 1, "reason": "wrong"})
    assert r.status_code == 200 and r.json()["draft"]["rejection_reason"] == "wrong"
    assert client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2}).status_code == 409
    assert provider.sent == []


# --- send -----------------------------------------------------------------------------------


def test_approve_then_explicit_send(client, session, provider):
    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    assert provider.sent == []  # approval alone never sends
    r = client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2})
    assert r.status_code == 200 and r.json()["outcome"] == "sent"
    assert r.json()["draft"]["provider_message_id"] == "fake-sent-1"
    assert len(provider.sent) == 1 and provider.sent[0].to == SENDER
    assert client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 3}).status_code == 409
    assert len(provider.sent) == 1


@pytest.mark.parametrize("field", ["to", "recipient", "body", "subject"])
def test_send_rejects_any_recipient_or_content_field(client, session, provider, field):
    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    r = client.post(
        f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2, field: "evil@example.com"}
    )
    assert r.status_code == 422 and provider.sent == []


def test_send_status_codes_for_blocked_and_failed(client, session, provider):
    blocked = add_draft(session, sender="nobody@example.net", contact=False)
    client.post(f"/drafts/{blocked.id}/approve", headers=H, json={"expected_version": 1})
    r = client.post(f"/drafts/{blocked.id}/send", headers=H, json={"expected_version": 2})
    assert r.status_code == 409 and r.json()["outcome"] == "blocked" and r.json()["reason"] == "no_contact"

    failing = add_draft(session)
    client.post(f"/drafts/{failing.id}/approve", headers=H, json={"expected_version": 1})
    provider.fail_next = "rejected"
    r = client.post(f"/drafts/{failing.id}/send", headers=H, json={"expected_version": 2})
    assert r.status_code == 502 and r.json()["outcome"] == "send_failed"


def test_unknown_send_then_reconcile_and_resolve_over_http(client, session, provider, settings_box):
    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    provider.fail_next = "timeout_not_sent"
    r = client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2})
    assert r.status_code == 502 and r.json()["outcome"] == "send_unknown"
    r = client.post(f"/drafts/{draft.id}/reconcile", headers=H)
    assert r.status_code == 200 and r.json()["outcome"] == "send_unknown"
    version = r.json()["draft"]["version"]
    r = client.post(
        f"/drafts/{draft.id}/resolve-send",
        headers=H,
        json={"expected_version": version, "outcome": "not_sent"},
    )
    assert r.status_code == 409  # within the lease
    settings_box["settings"] = dataclasses.replace(BASE_SETTINGS, send_lease_s=1e-9)
    r = client.post(
        f"/drafts/{draft.id}/resolve-send",
        headers=H,
        json={"expected_version": version, "outcome": "not_sent"},
    )
    assert r.status_code == 200 and r.json()["draft"]["status"] == "send_failed"
    assert [a.action for a in audit_rows(session) if a.action.startswith("send.")] == [
        "send.claim",
        "send.unknown",
        "send.reconcile_fallback",  # the thread lookup after the Message-ID missed (ADR 0023)
        "send.reconcile",
        "send.reconcile_fallback",
        "send.resolve",
    ]


def test_unknown_draft_is_404(client):
    assert client.get("/drafts/00000000-0000-0000-0000-000000000000", headers=H).status_code == 404


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/drafts/{id}/approve", r'{"expected_version": 1, "acknowledged_flags": ["\ud800"]}'),
        ("/drafts/{id}/edit", r'{"expected_version": 1, "body": "\ud800"}'),
        ("/drafts/{id}/reject", r'{"expected_version": 1, "reason": "\ud800"}'),
        ("/drafts/{id}/reject", r'{"expected_version": 1, "reason": "no", "\ud800": 1}'),
        ("/extractions/{id}/correct", r'{"expected_version": 1, "fields": {"vendor": "\ud800"}}'),
        ("/extractions/{id}/correct", r'{"expected_version": 1, "fields": {"\ud800": "x"}}'),
        ("/extractions/{id}/reject", r'{"expected_version": 1, "reason": "\ud800"}'),
        ("/extractions/{id}/reject", r'{"expected_version": "\ud800", "reason": "no"}'),
    ],
)
def test_invalid_unicode_is_a_4xx(client, path, body):  # noqa: F811
    response = client.post(
        path.format(id=uuid.uuid4()), content=body, headers={**H, "Content-Type": "application/json"}
    )
    assert 400 <= response.status_code < 500, response.text


# --- queued sends (task 2.9) ----------------------------------------------------------------


@pytest.fixture
def night(client):
    now = [NOW.replace(hour=22)]
    app.dependency_overrides[deps.get_clock] = lambda: lambda: now[0]
    return now


def test_a_send_at_night_is_202_queued_shown_and_cancelled(client, session, provider, night):
    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    assert client.get(f"/drafts/{draft.id}", headers=H).json()["queued_send"] is None
    r = client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2})
    assert r.status_code == 202 and r.json()["outcome"] == "queued"
    queued = r.json()["draft"]["queued_send"]
    assert queued["state"] == "queued" and queued["due_at"] == r.json()["retry_at"]
    assert "requested_by" not in queued

    for later, state in ((timedelta(hours=11), "overdue"), (timedelta(days=2), "expired")):
        night[0] = NOW.replace(hour=22) + later
        assert client.get(f"/drafts/{draft.id}", headers=H).json()["queued_send"]["state"] == state

    url = f"/drafts/{draft.id}/cancel-send"
    assert client.post(url, headers=H, json={"request_id": str(draft.id)}).status_code == 409
    r = client.post(url, headers=H, json={"request_id": queued["request_id"]})
    assert r.status_code == 200 and r.json()["outcome"] == "cancelled"
    assert r.json()["draft"]["queued_send"] is None and r.json()["draft"]["status"] == "approved"
    assert client.post(url, headers=H, json={"request_id": queued["request_id"]}).status_code == 409
    assert provider.sent == []


def test_a_request_left_on_a_sent_draft_is_not_shown(client, session, night):
    draft = add_draft(session)
    client.post(f"/drafts/{draft.id}/approve", headers=H, json={"expected_version": 1})
    client.post(f"/drafts/{draft.id}/send", headers=H, json={"expected_version": 2})
    d = reload(session, draft.id)
    d.status, d.version = "sent", d.version + 2
    session.commit()
    assert client.get(f"/drafts/{draft.id}", headers=H).json()["queued_send"] is None
