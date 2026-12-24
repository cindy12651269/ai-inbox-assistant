"""Slack notifications (task 1.9, ADR 0022): stubbed webhook, no network, no content in notices."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditLog, Message, Task
from app.domain.notify import NotifyError, notice_text, task_link, valid_webhook_url
from app.domain.tasks import TaskKind
from app.notify.slack import SlackNotifier
from app.services import tasks as tasks_svc
from app.services.notify import notify_task
from app.services.triage import triage_message
from tests.factories import ORG, audit_rows
from tests.signin import SUPABASE
from tests.test_api import H, client, provider, settings_box  # noqa: F401
from tests.test_memory import add_message
from tests.test_triage_flow import DRAFT_OK, ScriptedLLM, _deps

URL = "https://hooks.slack.com/services/T000/B000/SECRETSECRETSECRET"
SUBJECT = "Refund for order 99812 please"


class Stub:
    """A Slack that records what it is sent and answers with a fixed status or error."""

    def __init__(self, status=200, error: Exception | None = None):
        self.status, self.error, self.requests = status, error, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error:
            raise self.error
        return httpx.Response(self.status, text="ok")

    def notifier(self) -> SlackNotifier:
        return SlackNotifier(URL, transport=httpx.MockTransport(self))

    @property
    def bodies(self) -> list[str]:
        return [json.loads(r.content)["text"] for r in self.requests]


def notified_at(session, task):
    session.expire_all()  # the service updates with SQL, not through the loaded object
    return session.get(Task, task.id).notified_at


def urgent_task(session, **kw):
    msg = add_message(session)
    task, _ = tasks_svc.create_urgent_task(session, org_id=ORG, message_id=msg.id, actor="agent:triage")
    session.commit()
    return task


# --- rules and config -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/services/a/b/c",
        "https://evil.example.com/services/a/b/c",
        "https://hooks.slack.com.evil.com/services/a",
        "https://hooks.slack.com@evil.com/services/a",
        "https://user:pw@hooks.slack.com/services/a",
        "https://hooks.slack.com:8443/services/a",
        "https://hooks.slack.com/other/a",
        "",
        "not a url",
    ],
)
def test_only_slack_webhooks_are_accepted(url):
    assert not valid_webhook_url(url)
    if url:
        with pytest.raises(ValueError, match="hooks.slack.com") as err:
            Settings.from_env({"SLACK_WEBHOOK_URL": url})
        assert url not in str(err.value)


def test_settings_read_the_webhook_but_never_print_it():
    settings = Settings.from_env({"SLACK_WEBHOOK_URL": URL, "APP_BASE_URL": "https://inbox.example.com"})
    assert settings.slack_webhook_url == URL
    assert "SECRET" not in repr(settings) and "SECRET" not in repr(SlackNotifier(URL))
    assert Settings.from_env({"SLACK_WEBHOOK_URL": ""}).slack_webhook_url is None
    with pytest.raises(ValueError, match="APP_BASE_URL"):
        Settings.from_env({"APP_BASE_URL": "ftp://x"})


def test_notice_has_only_id_kind_urgency_and_link(session):
    task = urgent_task(session)
    link = task_link("https://inbox.example.com/", task.id)
    assert link == f"https://inbox.example.com/tasks/{task.id}"
    text = notice_text(task.id, task.kind, task.urgency, link)
    assert text == f"New urgent task {task.id} (urgency: urgent) {link}"
    assert notice_text(task.id, "todo", "low", None) == f"New todo task {task.id} (urgency: low)"
    with pytest.raises(ValueError):
        notice_text(task.id, "Refund for order 99812", "low", None)  # free text is not a kind


# --- the service ----------------------------------------------------------------------------


def test_notify_posts_once_and_audits_without_values(session):
    task, slack = urgent_task(session), Stub()
    assert notify_task(session, slack.notifier(), task, link_base="https://inbox.example.com") is True
    assert notify_task(session, slack.notifier(), task, link_base=None) is False  # idempotent
    assert slack.bodies == [
        f"New urgent task {task.id} (urgency: urgent) https://inbox.example.com/tasks/{task.id}"
    ]
    assert str(slack.requests[0].url) == URL
    [row] = audit_rows(session, "notify.sent")
    assert row.entity == f"task:{task.id}" and row.payload["http_status"] == 200
    assert (row.payload["kind"], row.payload["urgency"], row.payload["channel"]) == (
        "urgent",
        "urgent",
        "slack",
    )
    assert "SECRET" not in str(row.payload) and "hooks.slack" not in str(row.payload)
    assert notified_at(session, task) is not None


def test_a_missing_notifier_does_nothing(session):
    task = urgent_task(session)
    assert notify_task(session, None, task, link_base=None) is False
    assert notified_at(session, task) is None
    assert audit_rows(session, "notify.sent") == []


def test_a_slack_error_is_audited_and_the_notice_can_be_retried(session):
    task, bad = urgent_task(session), Stub(status=500)
    assert notify_task(session, bad.notifier(), task, link_base=None) is False
    [row] = audit_rows(session, "notify.failed")
    assert (row.payload["reason"], row.payload["http_status"], row.payload["delivery_unknown"]) == (
        "http_status",
        500,
        False,
    )
    assert notified_at(session, task) is None  # definitely not delivered: released
    assert notify_task(session, Stub().notifier(), task, link_base=None) is True


@pytest.mark.parametrize(
    ("error", "unknown"),
    [
        (httpx.ConnectError("boom " + URL), False),
        (httpx.ReadTimeout("slow " + URL), True),
    ],
)
def test_failures_never_leak_the_url_and_a_timeout_is_not_resent(session, error, unknown):
    task, slack = urgent_task(session), Stub(error=error)
    assert notify_task(session, slack.notifier(), task, link_base=None) is False
    [row] = audit_rows(session, "notify.failed")
    assert row.payload["delivery_unknown"] is unknown
    assert "SECRET" not in str(row.payload) and "hooks.slack" not in str(row.payload)
    assert (notified_at(session, task) is not None) is unknown
    again = Stub()
    assert notify_task(session, again.notifier(), task, link_base=None) is (not unknown)


def test_a_redirect_is_a_failure_not_followed():
    slack = Stub(status=302)
    with pytest.raises(NotifyError) as err:
        slack.notifier().post("x")
    assert err.value.status == 302 and len(slack.requests) == 1


def test_a_failing_notifier_object_never_raises(session):
    class Broken:
        channel = "slack"

        def post(self, text):
            raise RuntimeError("unexpected " + URL)

    task = urgent_task(session)
    assert notify_task(session, Broken(), task, link_base=None) is False  # swallowed


def test_the_url_is_not_logged(session, caplog):
    caplog.set_level(logging.DEBUG)
    task = urgent_task(session)
    notify_task(session, Stub(error=httpx.ReadTimeout("x")).notifier(), task, link_base=None)
    notify_task(session, Stub().notifier(), urgent_task_2(session), link_base=None)
    assert "SECRET" not in caplog.text


def urgent_task_2(session):
    msg = add_message(session, n=2)
    task, _ = tasks_svc.create_urgent_task(session, org_id=ORG, message_id=msg.id, actor="agent:triage")
    session.commit()
    return task


# --- the triage flow ------------------------------------------------------------------------

URGENT_OK = json.dumps({"level": "urgent", "reasons": ["customer is angry"]})


def run_flow(session, slack: Stub | None, urgency=URGENT_OK, draft=DRAFT_OK):
    msg = add_message(session)
    msg.subject = SUBJECT
    session.commit()
    llm = ScriptedLLM(urgency=urgency, draft=draft)
    deps = _deps(
        llm, notifier=slack.notifier() if slack else None, notice_link_base="https://inbox.example.com"
    )
    return msg, triage_message(session, msg.id, deps)


def test_an_urgent_message_posts_one_notice_with_no_content(session):
    slack = Stub()
    msg, result = run_flow(session, slack)
    assert result.outcome == "drafted"
    [task] = session.scalars(select(Task)).all()
    assert (task.kind, task.urgency, task.message_id) == ("urgent", "urgent", msg.id)
    [body] = slack.bodies
    assert body == f"New urgent task {task.id} (urgency: urgent) https://inbox.example.com/tasks/{task.id}"
    for secret in (SUBJECT, "99812", msg.sender, msg.body[:20]):
        assert secret not in body
    assert len(audit_rows(session, "notify.sent")) == 1
    # Rerunning the flow on the same message (a reset to new) cannot notify a second time.
    msg.triage_status = "new"
    session.commit()
    tasks_svc.create_urgent_task(session, org_id=ORG, message_id=msg.id, actor="x")
    assert notify_task(session, slack.notifier(), task, link_base=None) is False
    assert len(slack.requests) == 1


def test_urgent_but_undraftable_still_notifies(session):
    slack = Stub()
    _, result = run_flow(session, slack, draft="not json")
    assert result.outcome == "needs_human"
    assert len(slack.requests) == 1


@pytest.mark.parametrize("level", ["low", "normal", "high"])
def test_other_levels_do_not_notify(session, level):
    slack = Stub()
    run_flow(session, slack, urgency=json.dumps({"level": level, "reasons": []}))
    assert slack.requests == [] and session.scalars(select(Task)).all() == []


def test_without_a_notifier_triage_is_unchanged(session):
    _, result = run_flow(session, None)
    assert result.outcome == "drafted" and session.scalars(select(Task)).all() == []


@pytest.mark.parametrize("slack", [Stub(status=500), Stub(error=httpx.ConnectError("down"))])
def test_a_slack_outage_never_blocks_intake(session, slack):
    msg, result = run_flow(session, slack)
    assert result.outcome == "drafted"
    assert session.get(Message, msg.id).triage_status == "drafted"
    assert len(audit_rows(session, "notify.failed")) == 1
    assert len(audit_rows(session, "draft.create")) == 1


def test_a_task_table_failure_never_blocks_intake(session, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tasks are down")

    monkeypatch.setattr("app.services.triage.create_urgent_task", boom)
    slack = Stub()
    msg, result = run_flow(session, slack)
    assert result.outcome == "drafted" and slack.requests == []
    assert session.get(Message, msg.id).triage_status == "drafted"


# --- the API --------------------------------------------------------------------------------


def test_adding_a_task_over_http_notifies_once_without_the_title(client, settings_box, session):  # noqa: F811
    from app.api import deps

    slack = Stub()
    settings_box["settings"] = Settings.from_env(
        {
            "SUPABASE_URL": SUPABASE,
            "APP_BASE_URL": "https://inbox.example.com",
        }
    )
    from app.main import app

    app.dependency_overrides[deps.get_notifier] = lambda: slack.notifier()
    created = client.post("/tasks", headers=H, json={"kind": "callback", "title": SUBJECT}).json()
    assert slack.bodies == [
        f"New callback task {created['id']} (urgency: normal) https://inbox.example.com/tasks/{created['id']}"
    ]
    assert SUBJECT not in slack.bodies[0]
    assert client.get(f"/tasks/{created['id']}", headers=H).json()["id"] == created["id"]
    assert len(audit_rows(session, "notify.sent")) == 1


def test_a_slack_outage_does_not_fail_task_creation(client, session):  # noqa: F811
    from app.api import deps
    from app.main import app

    app.dependency_overrides[deps.get_notifier] = lambda: Stub(status=500).notifier()
    response = client.post("/tasks", headers=H, json={"title": "x"})
    assert response.status_code == 201
    assert len(audit_rows(session, "notify.failed")) == 1
    assert session.scalar(select(AuditLog.id).where(AuditLog.action == "task.create")) is not None
    assert TaskKind.TODO.value == response.json()["kind"]
