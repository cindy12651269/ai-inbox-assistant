"""Tasks (task 1.9, ADR 0022): rules, service, API, org isolation, versions and audit."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.models import AuditLog, Task
from app.domain.tasks import MAX_TITLE, TaskKind, TaskRefused, TaskStatus, clean_title
from app.domain.triage import UrgencyLevel
from app.services import tasks as svc
from tests.factories import ORG, OTHER_ORG, audit_rows
from tests.test_api import H_OTHER, H, _call, client, provider, settings_box  # noqa: F401
from tests.test_memory import add_message

ACTOR = "reviewer:ana"
PHONE = "415-555-0134"


def make(session, title="Call back about the order", org=ORG, **kw):
    kw = {"kind": TaskKind.CALLBACK, **kw}
    task, _ = svc.create_task(session, org_id=org, title=title, actor=ACTOR, **kw)
    session.commit()
    return task


# --- rules ----------------------------------------------------------------------------------


def test_title_is_trimmed_and_masked():
    masked = clean_title("  Call maria.lopez@example.com  ")
    assert "maria.lopez" not in masked and masked.startswith("Call ")
    assert PHONE not in clean_title(f"Call {PHONE}")


@pytest.mark.parametrize("title", ["", "   ", "x" * (MAX_TITLE + 1)])
def test_bad_titles_are_refused_without_echoing_them(title):
    with pytest.raises(TaskRefused) as err:
        clean_title(title)
    assert title.strip() not in str(err.value) or not title.strip()


# --- service --------------------------------------------------------------------------------


def test_create_stores_masked_title_and_audits_without_it(session):
    task = make(session, title=f"Call back {PHONE}")
    assert PHONE not in task.title and task.version == 1 and task.status == "open"
    rows = audit_rows(session, "task.create")
    assert len(rows) == 1
    payload = rows[0].payload
    assert payload["task_id"] == str(task.id) and payload["kind"] == "callback"
    assert PHONE not in str(payload) and "Call back" not in str(payload)


def test_a_message_of_another_org_is_not_found(session):
    msg = add_message(session, org=OTHER_ORG, n=7)
    with pytest.raises(LookupError):
        svc.create_task(session, org_id=ORG, kind=TaskKind.TODO, title="x", message_id=msg.id, actor=ACTOR)
    assert session.scalars(select(Task)).all() == []


def test_urgent_task_is_made_once_per_message_and_its_title_is_fixed(session):
    msg = add_message(session)
    msg.subject = "Refund for card 4111 1111 1111 1111"
    first, created = svc.create_urgent_task(session, org_id=ORG, message_id=msg.id, actor="agent:triage")
    again, created_again = svc.create_urgent_task(
        session, org_id=ORG, message_id=msg.id, actor="agent:triage"
    )
    session.commit()
    assert (created, created_again) == (True, False) and again.id == first.id
    assert first.title == "Urgent message to review" and first.urgency == "urgent"
    assert len(session.scalars(select(Task)).all()) == 1
    assert len(audit_rows(session, "task.create")) == 1


def test_the_dedupe_key_is_unique_per_org_in_the_database(session):
    session.add(Task(org_id=ORG, kind="todo", title="a", dedupe_key="k", created_by=ACTOR))
    session.add(Task(org_id=OTHER_ORG, kind="todo", title="b", dedupe_key="k", created_by=ACTOR))
    session.add(Task(org_id=ORG, kind="todo", title="c", dedupe_key=None, created_by=ACTOR))
    session.add(Task(org_id=ORG, kind="todo", title="d", dedupe_key=None, created_by=ACTOR))
    session.commit()  # another org, or no key at all, may repeat
    session.add(Task(org_id=ORG, kind="todo", title="e", dedupe_key="k", created_by=ACTOR))
    with pytest.raises(IntegrityError):
        session.commit()


def test_update_bumps_the_version_and_a_stale_one_conflicts(session):
    task = make(session)
    updated = svc.update_task(
        session, org_id=ORG, task_id=task.id, expected_version=1, status=TaskStatus.DONE, actor=ACTOR
    )
    session.commit()
    assert (updated.status, updated.version) == ("done", 2)
    with pytest.raises(svc.VersionConflict):
        svc.update_task(session, org_id=ORG, task_id=task.id, expected_version=1, title="new", actor=ACTOR)
    session.rollback()
    row = audit_rows(session, "task.update")[0].payload
    assert row["changed"] == ["status"] and row["from_status"] == "open"


def test_update_with_nothing_to_change_is_refused(session):
    task = make(session)
    with pytest.raises(TaskRefused):
        svc.update_task(session, org_id=ORG, task_id=task.id, expected_version=1, actor=ACTOR)


def test_another_orgs_task_is_not_found(session):
    task = make(session)
    with pytest.raises(LookupError):
        svc.update_task(
            session, org_id=OTHER_ORG, task_id=task.id, expected_version=1, title="x", actor=ACTOR
        )
    assert svc.list_tasks(session, OTHER_ORG) == []


def test_list_filters_by_status_and_org(session):
    a, b = make(session, title="a"), make(session, title="b")
    svc.update_task(
        session, org_id=ORG, task_id=b.id, expected_version=1, status=TaskStatus.DONE, actor=ACTOR
    )
    make(session, title="c", org=OTHER_ORG)
    session.commit()
    assert [t.id for t in svc.list_tasks(session, ORG, status=TaskStatus.OPEN)] == [a.id]
    assert len(svc.list_tasks(session, ORG)) == 2


# --- API ------------------------------------------------------------------------------------

ENDPOINTS = [
    ("get", "/tasks", None),
    ("post", "/tasks", {"title": "x"}),
    ("patch", "/tasks/{id}", {"expected_version": 1, "title": "x"}),
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
@pytest.mark.parametrize("headers", [{}, {"X-Dev-Reviewer": "ana"}, {"X-Dev-Org": ORG}])
def test_missing_identity_is_401(client, session, method, path, body, headers):  # noqa: F811
    assert _call(client, method, path, body, uuid.uuid4(), headers).status_code == 401
    assert session.scalars(select(Task)).all() == []


def test_add_list_and_edit_over_http(client, session):  # noqa: F811
    created = client.post("/tasks", headers=H, json={"kind": "callback", "title": f"Call {PHONE}"})
    assert created.status_code == 201
    body = created.json()
    assert (body["kind"], body["status"], body["version"], body["created_by"]) == (
        "callback",
        "open",
        1,
        "reviewer:ana",
    )
    assert PHONE not in created.text
    assert [t["id"] for t in client.get("/tasks", headers=H).json()] == [body["id"]]
    assert client.get("/tasks", headers=H_OTHER).json() == []
    done = client.patch(f"/tasks/{body['id']}", headers=H, json={"expected_version": 1, "status": "done"})
    assert (done.status_code, done.json()["version"]) == (200, 2)
    assert client.get("/tasks", headers=H, params={"status": "open"}).json() == []


def test_stale_version_is_409_and_changes_nothing(client, session):  # noqa: F811
    task_id = client.post("/tasks", headers=H, json={"title": "x"}).json()["id"]
    assert (
        client.patch(f"/tasks/{task_id}", headers=H, json={"expected_version": 1, "title": "y"}).status_code
        == 200
    )
    stale = client.patch(f"/tasks/{task_id}", headers=H, json={"expected_version": 1, "title": "z"})
    assert stale.status_code == 409
    session.expire_all()
    assert session.scalar(select(Task.title)) == "y"


def test_another_orgs_task_is_404_over_http(client, session):  # noqa: F811
    task_id = client.post("/tasks", headers=H, json={"title": "x"}).json()["id"]
    other = client.patch(f"/tasks/{task_id}", headers=H_OTHER, json={"expected_version": 1, "title": "y"})
    assert other.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"title": ""},
        {"title": "x", "kind": "urgent"},
        {"title": "x", "kind": "bogus"},
        {"title": "x", "extra": 1},
        {"title": "x", "message_id": str(uuid.uuid4())},  # not a message of this org
    ],
)
def test_bad_requests_write_nothing(client, session, body):  # noqa: F811
    assert client.post("/tasks", headers=H, json=body).status_code in (404, 422)
    assert session.scalars(select(Task)).all() == []
    assert session.scalars(select(AuditLog)).all() == []


def test_a_patch_without_changes_is_422(client):  # noqa: F811
    task_id = client.post("/tasks", headers=H, json={"title": "x"}).json()["id"]
    assert client.patch(f"/tasks/{task_id}", headers=H, json={"expected_version": 1}).status_code == 422


def test_urgency_values_are_the_triage_levels(client):  # noqa: F811
    ok = client.post("/tasks", headers=H, json={"title": "x", "urgency": UrgencyLevel.HIGH.value})
    assert ok.status_code == 201 and ok.json()["urgency"] == "high"
    assert client.post("/tasks", headers=H, json={"title": "x", "urgency": "asap"}).status_code == 422
