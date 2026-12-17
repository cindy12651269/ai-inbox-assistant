"""Contact memory over HTTP (task 1.8, ADR 0020): identity, org isolation, versions, no addresses."""

from __future__ import annotations

import logging
import uuid

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditLog, ContactMemory
from app.domain.memory import contact_key
from tests.factories import ORG, OTHER_ORG, add_contact, audit_rows
from tests.test_api import H_OTHER, H, _call, client, provider, settings_box  # noqa: F401
from tests.test_memory import SENDER, add_message

ENDPOINTS = [
    ("get", "/memories", None),
    ("post", "/memories", {"message_id": str(uuid.uuid4()), "text": "x"}),
    ("patch", "/memories/{id}", {"expected_version": 1, "text": "x"}),
    ("delete", "/memories/{id}?expected_version=1", None),
]


def make(client, session, text="Prefers phone calls", org=ORG, headers=H):  # noqa: F811
    msg = add_message(session, org=org, n=uuid.uuid4().int % 10**6)
    response = client.post("/memories", headers=headers, json={"message_id": str(msg.id), "text": text})
    session.rollback()
    return msg, response


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Dev-Reviewer": "ana"}, {"X-Dev-Org": ORG}, {"X-Dev-Reviewer": "a@b.com", "X-Dev-Org": ORG}],
)
def test_missing_or_invalid_identity_is_401(client, session, method, path, body, headers):  # noqa: F811
    assert _call(client, method, path, body, uuid.uuid4(), headers).status_code == 401
    assert session.scalars(select(ContactMemory)).all() == []


@pytest.mark.parametrize("env", [{"DEV_REVIEWER_HEADER_ENABLED": ""}, {"APP_ENV": "production"}])
def test_identity_fails_closed(client, settings_box, env):  # noqa: F811
    settings_box["settings"] = Settings.from_env({"DEV_REVIEWER_HEADER_ENABLED": "true", **env})
    assert client.get("/memories", headers=H).status_code == 401


def test_add_then_list_shows_the_source_and_never_an_address(client, session):  # noqa: F811
    msg, created = make(client, session)
    assert created.status_code == 201
    body = created.json()
    assert (body["source"], body["version"], body["created_by"]) == ("manual", 1, "reviewer:ana")
    assert body["contact_key"] == contact_key(ORG, SENDER)
    assert SENDER not in created.text
    listed = client.get("/memories", headers=H, params={"contact_key": body["contact_key"]})
    assert [m["id"] for m in listed.json()] == [body["id"]]
    assert client.get("/memories", headers=H, params={"contact_key": "0" * 64}).json() == []
    assert client.get("/memories", headers=H, params={"contact_key": SENDER}).status_code == 422


def test_other_org_cannot_see_edit_delete_or_attach_to_it(client, session):  # noqa: F811
    msg, created = make(client, session)
    memory_id = created.json()["id"]
    assert client.get("/memories", headers=H_OTHER).json() == []
    patch = client.patch(f"/memories/{memory_id}", headers=H_OTHER, json={"expected_version": 1, "text": "x"})
    assert patch.status_code == 404
    assert client.delete(f"/memories/{memory_id}?expected_version=1", headers=H_OTHER).status_code == 404
    posted = client.post("/memories", headers=H_OTHER, json={"message_id": str(msg.id), "text": "x"})
    assert posted.status_code == 404  # another org's message
    session.expire_all()
    assert session.get(ContactMemory, uuid.UUID(memory_id)).text == "Prefers phone calls"


def test_patch_and_delete_need_the_current_version_else_409(client, session):  # noqa: F811
    _, created = make(client, session)
    memory_id = created.json()["id"]
    ok = client.patch(
        f"/memories/{memory_id}", headers=H, json={"expected_version": 1, "text": "Prefers email"}
    )
    assert ok.status_code == 200 and ok.json()["version"] == 2 and ok.json()["text"] == "Prefers email"
    stale = client.patch(f"/memories/{memory_id}", headers=H, json={"expected_version": 1, "text": "lost"})
    assert stale.status_code == 409 and "lost" not in stale.text
    assert client.delete(f"/memories/{memory_id}?expected_version=1", headers=H).status_code == 409
    session.expire_all()
    assert session.get(ContactMemory, uuid.UUID(memory_id)).text == "Prefers email"
    session.rollback()  # end the read: the client shares this SQLite connection
    assert client.delete(f"/memories/{memory_id}", headers=H).status_code == 422  # version is required
    assert client.delete(f"/memories/{memory_id}?expected_version=2", headers=H).status_code == 204
    session.expire_all()
    assert session.get(ContactMemory, uuid.UUID(memory_id)) is None
    session.rollback()
    assert client.delete(f"/memories/{memory_id}?expected_version=2", headers=H).status_code == 404
    assert client.get("/memories", headers=H).json() == []


def test_validation_and_unknown_fields(client, session):  # noqa: F811
    msg = add_message(session)
    for body in (
        {"message_id": str(msg.id), "text": ""},
        {"message_id": str(msg.id), "text": "x" * 501},
        {"message_id": str(msg.id), "text": "ok", "source": "message"},
        {"message_id": str(msg.id), "text": "ok", "contact_email": SENDER},
    ):
        assert client.post("/memories", headers=H, json=body).status_code == 422
    assert session.scalars(select(ContactMemory)).all() == []


def test_an_opted_out_contact_still_allows_a_manual_memory_over_the_api(client, session):  # noqa: F811
    add_contact(session, org_id=ORG, email=SENDER, consents=("email",), opted_out=True)
    assert make(client, session)[1].status_code == 201


def test_no_address_or_text_in_audit_logs_or_error_bodies(client, session, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    text = "Mail maria@example.com about the Orchid order"
    _, created = make(client, session, text)
    memory_id = created.json()["id"]
    client.patch(f"/memories/{memory_id}", headers=H, json={"expected_version": 9, "text": text})
    client.patch(f"/memories/{memory_id}", headers=H, json={"expected_version": 1, "text": "Orchid again"})
    client.delete(f"/memories/{memory_id}?expected_version=2", headers=H)
    client.post("/memories", headers=H, json={"message_id": str(uuid.uuid4()), "text": text})
    session.expire_all()
    rows = [(r.action, r.entity, r.actor, r.payload) for r in session.scalars(select(AuditLog))]
    assert {r[0] for r in rows} == {"memory.create", "memory.update", "memory.delete"}
    dump = str(rows) + caplog.text
    for secret in (SENDER, "maria@", "Orchid", "Mail"):
        assert secret not in dump
    assert len(audit_rows(session)) == 3  # the refused calls wrote nothing
    assert OTHER_ORG not in dump
