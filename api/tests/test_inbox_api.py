"""GET /me, /messages and /messages/{id} (task 2.1). On Postgres the app is under row level
security (the `app_db` fixture)."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.db.models import Message, MessageAttachment
from app.db.org import bind_org
from app.services import orgs
from tests.factories import NOW, add_draft, add_extraction
from tests.signin import ANA, BEN, Keys, bearer, client_for


def _message(session, org_id: str, *, minutes: int = 0, **fields) -> Message:
    n = uuid.uuid4().hex
    values = {
        "org_id": org_id,
        "provider": "fake",
        "provider_id": n,
        "thread_id": n,
        "sender": "maria.lopez@example.com",
        "subject": f"{org_id} at {minutes}",
        "body": "Hello, where is my order?",
        "received_at": NOW + timedelta(minutes=minutes),
    }
    message = Message(**{**values, **fields})
    session.add(message)
    session.commit()
    return message


@pytest.fixture
def inbox(app_db):
    """(client, ids): acme has two plain messages received at the same moment, a newer one with a
    draft and an older one with a PDF; globex has one with a PDF."""
    app, owner = app_db
    ids = {}
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="Acme Ltd", user_id=ANA, role="owner")
        orgs.add_member(s, org_id="globex", name="", user_id=BEN, role="reviewer")
        bind_org(s, "acme")
        draft = add_draft(s, org_id="acme", flags=("price",), created_at=NOW)
        drafted = s.get(Message, draft.message_id)
        drafted.received_at = NOW + timedelta(hours=1)
        s.commit()
        ids["draft"], ids["drafted"] = str(draft.id), str(draft.message_id)
        ids["twins"] = sorted((str(_message(s, "acme").id) for _ in range(2)), reverse=True)
        ids["pdf"], ids["extraction"] = _with_pdf(s, "acme")
        bind_org(s, "globex")
        ids["other"], _ = _with_pdf(s, "globex")
    return client_for(app, Keys()), ids


def _with_pdf(session, org_id: str) -> tuple[str, str]:
    """A message with a PDF, an hour older than the rest."""
    extraction = add_extraction(session, org_id=org_id)
    attachment = session.query(MessageAttachment).filter_by(document_id=extraction.document_id).one()
    message = session.get(Message, attachment.message_id)
    message.received_at = NOW - timedelta(hours=1)
    session.commit()
    return str(message.id), str(extraction.id)


def test_me_names_the_org_role_and_mail_provider(inbox):
    client, _ = inbox
    assert client.get("/me", headers=bearer()).json() == {
        "org": {"id": "acme", "name": "Acme Ltd"},
        "role": "owner",
        "mail_provider": "fake",
    }
    assert client.get("/me", headers=bearer(BEN)).json()["org"] == {"id": "globex", "name": "globex"}
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers=bearer(uuid.uuid4())).status_code == 403


def test_messages_are_newest_first_and_carry_no_body(inbox):
    client, ids = inbox
    page = client.get("/messages", headers=bearer()).json()
    assert [m["id"] for m in page["items"]] == [ids["drafted"], *ids["twins"], ids["pdf"]]
    assert page["next_cursor"] is None
    assert all("body" not in m for m in page["items"])
    first, plain, last = page["items"][0], page["items"][1], page["items"][3]
    assert first["draft"] == {
        "id": ids["draft"],
        "status": "pending",
        "urgency": "normal",
        "guardrail_flags": ["price"],
    }
    assert first["triage_status"] == "drafted" and not first["has_attachments"]
    assert plain["draft"] is None and plain["triage_status"] == "new"
    assert last["has_attachments"]


def test_the_cursor_walks_every_message_once(inbox):
    client, ids = inbox
    seen, cursor = [], ""
    for _ in range(5):
        page = client.get(f"/messages?limit=1&cursor={cursor}", headers=bearer()).json()
        seen += [m["id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [ids["drafted"], *ids["twins"], ids["pdf"]]
    for query in ("limit=0", "limit=101", "cursor=nonsense"):
        assert client.get(f"/messages?{query}", headers=bearer()).status_code == 422, query


def test_one_message_with_its_draft_and_attachments(inbox):
    client, ids = inbox
    drafted = client.get(f"/messages/{ids['drafted']}", headers=bearer()).json()
    assert drafted["body"] == "Hello, where is my order?"
    assert drafted["draft_id"] == ids["draft"] and drafted["attachments"] == []
    pdf = client.get(f"/messages/{ids['pdf']}", headers=bearer()).json()
    assert pdf["draft_id"] is None
    assert pdf["attachments"] == [{"filename": "invoice.pdf", "extraction_id": ids["extraction"]}]


def test_another_orgs_message_is_not_found(inbox):
    client, ids = inbox
    for message_id in (ids["other"], str(uuid.uuid4())):
        assert client.get(f"/messages/{message_id}", headers=bearer()).status_code == 404
    listed = client.get("/messages", headers=bearer(BEN)).json()["items"]
    assert [m["id"] for m in listed] == [ids["other"]]


def _search(client, user=ANA, **params) -> list[str]:
    response = client.get("/messages", params=params, headers=bearer(user))
    assert response.status_code == 200
    return [m["id"] for m in response.json()["items"]]


def test_search_matches_sender_and_subject_in_the_callers_org_only(app_db):
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="Acme", user_id=ANA, role="reviewer")
        orgs.add_member(s, org_id="globex", name="Globex", user_id=BEN, role="owner")
        bind_org(s, "acme")
        refund = str(_message(s, "acme", minutes=1, subject="Refund 100%", sender="jo@example.com").id)
        quote = str(_message(s, "acme", minutes=2, subject="A quote", body="no Refund here").id)
        plain = str(_message(s, "acme", minutes=3, subject="Refund 100 please").id)
        bind_org(s, "globex")
        other = str(_message(s, "globex", subject="Refund 100%").id)
    client = client_for(app, Keys())
    assert _search(client, q="rEFUND") == [plain, refund]  # not the body, and not another org
    assert _search(client, q="JO@example") == [refund]
    assert _search(client, q="  quote ") == [quote]
    assert _search(client, q="100%") == [refund]  # a wildcard is an ordinary character
    assert _search(client, q="_") == [] == _search(client, q="' OR 1=1 --")
    assert _search(client, BEN, q="refund") == [other]
    first = client.get("/messages", params={"q": "refund", "limit": 1}, headers=bearer()).json()
    assert _search(client, q="refund", limit=1, cursor=first["next_cursor"]) == [refund]


def test_a_search_text_has_limits(inbox):
    client, _ = inbox
    assert client.get("/messages", params={"q": "x" * 100}, headers=bearer()).status_code == 200
    for bad in ("x" * 101, "", "   ", "a\x00b", "a\nb"):
        response = client.get("/messages", params={"q": bad}, headers=bearer())
        assert response.status_code == 422, repr(bad)
    assert client.get("/messages", params={"q": "x"}).status_code == 401


def test_the_access_log_holds_no_query(caplog):
    import logging

    from app.config import Settings
    from app.main import create_app, without_query

    create_app(Settings.from_env({}))
    create_app(Settings.from_env({}))
    log = logging.getLogger("uvicorn.access")
    assert log.filters.count(without_query) == 1
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        log.propagate, before = True, log.propagate
        try:
            args = ("127.0.0.1:1", "GET", "/messages?q=jo%40example.com", "1.1", 200)
            log.info('%s - "%s %s HTTP/%s" %d', *args)
        finally:
            log.propagate = before
    assert "/messages HTTP/1.1" in caplog.text and "example.com" not in caplog.text
