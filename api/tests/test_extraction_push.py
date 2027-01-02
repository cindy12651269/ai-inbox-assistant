"""Pushing validated extractions to a webhook (task 2.10, ADR 0042): rules, outbox, worker and API.

On Postgres the app connects as inbox_app, under row level security. The receiver is a local HTTP
server or a stand-in; nothing outside this computer is called. Synthetic data only."""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import socket
import threading
import time
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import select

from app.cli import extract as extract_cli
from app.cli import worker as worker_cli
from app.config import ExtractionWebhook, Settings
from app.db.models import AuditLog, Document, Extraction, ExtractionDelivery
from app.db.org import bind_org
from app.domain.audit_view import details
from app.domain.extraction import FIELD_NAMES, ExtractionStatus
from app.domain.extraction_push import (
    LEASE,
    MAX_ATTEMPTS,
    PUSHED,
    RETRY_AFTER,
    PushError,
    PushResult,
    event_body,
    signed_headers,
    signing_key,
    webhook_host,
)
from app.main import create_app
from app.ocr.fake import FakeOcrBackend, page
from app.push import pusher as pusher_module
from app.push.client import WebhookClient
from app.push.pusher import LOOK_EVERY_S, Pusher
from app.services import extraction as extraction_service
from app.services import extraction_push as service
from app.services import extraction_review as review
from app.services.review import Conflict, NotFound
from tests.factories import FIELD_VALUES, NOW, ORG, OTHER_ORG, REVIEWER, add_extraction
from tests.pg import needs_postgres
from tests.signin import ANA, BEN, Keys, bearer, client_for
from tests.test_automation import CAROL, world  # noqa: F401
from tests.test_extraction_service import clean, store
from tests.test_fields import INVOICE
from tests.test_worker import Run, _seed, _statuses

SECRET = "whsec_" + base64.b64encode(b"made-up-key-for-tests-only-00000").decode()
URL = "https://hooks.receiver.example/private-path-token"
ENV = {
    "EXTRACTION_WEBHOOK_URL": URL,
    "EXTRACTION_WEBHOOK_SECRET": SECRET,
    "EXTRACTION_WEBHOOK_ORG_ID": ORG,
}
OK = PushResult(http_status=200)
DOWN = PushResult(http_status=500)
# Nothing of these may reach a log line, an audit row, an error or a page.
SECRETS = (SECRET, SECRET.removeprefix("whsec_"), URL, "private-path-token")

_path = Path(__file__).parents[2] / "docs" / "examples" / "webhook_receiver.py"
_spec = importlib.util.spec_from_file_location("webhook_receiver", _path)
receiver_example = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receiver_example)


class Receiver:
    """Stands in for the HTTP client: answers what it is told, and keeps what it got."""

    def __init__(self, *answers: PushResult) -> None:
        self.answers = list(answers)
        self.answer = OK  # once `answers` is used up
        self.got: list[tuple[uuid.UUID, dict]] = []
        self.during = lambda: None

    def deliver(self, event_id, body):
        self.got.append((event_id, json.loads(body)))
        self.during()
        return self.answers.pop(0) if self.answers else self.answer


class Box:
    def __init__(self, app, owner) -> None:
        self.app, self.owner = app, owner
        self.now, self.clock = NOW, 1000.0
        self.lines: list[str] = []
        self.receiver = Receiver()

    def session(self, factory=None, org=ORG):
        s = (factory or self.app)()
        bind_org(s, org)
        return s

    def add(self, org=ORG, **kw) -> Extraction:
        with self.session(self.owner, org) as s:
            return add_extraction(s, org_id=org, **kw)

    def queued(self, org=ORG, **kw) -> Extraction:
        """A reviewer approved it, with the webhook set up."""
        x = self.add(org, **kw)
        self.act("approve", x, org=org)
        return x

    def act(self, action, x, *, version=1, push=True, org=ORG, **kw):
        if action in ("approve", "correct"):
            kw["push"] = push
        with self.session(org=org) as s:
            return getattr(review, action)(
                s,
                **{"org_id": org, "extraction_id": x.id, "reviewer": REVIEWER},
                **{"expected_version": version, "now": self.now},
                **kw,
            )

    def pusher(self, client=None, org=ORG) -> Pusher:
        return Pusher(
            self.app,
            client or self.receiver,
            org_id=org,
            now=lambda: self.now,
            clock=lambda: self.clock,
            log=self.lines.append,
        )

    def rows(self, org=ORG) -> list[ExtractionDelivery]:
        with self.session(self.owner, org) as s:
            query = select(ExtractionDelivery).where(ExtractionDelivery.org_id == org)
            return list(s.scalars(query.order_by(ExtractionDelivery.created_at)))

    def row(self, org=ORG) -> ExtractionDelivery:
        [row] = self.rows(org)
        return row

    def audit(self, prefix="push.", org=ORG) -> list[AuditLog]:
        with self.session(self.owner, org) as s:
            query = select(AuditLog).where(AuditLog.org_id == org, AuditLog.action.startswith(prefix))
            return list(s.scalars(query.order_by(AuditLog.created_at)))

    def outcomes(self) -> list[tuple]:
        return [(a.payload["attempt"], a.payload["outcome"]) for a in self.audit("push.attempt")]


@pytest.fixture
def box(app_db):
    return Box(*app_db)


# --- the rules ------------------------------------------------------------------------------------


def test_the_signature_matches_the_reference_librarys_vector():
    """The specification prints no secret with its example, so the vector is that of its own library:
    github.com/standard-webhooks/standard-webhooks, libraries/python/tests/test_webhooks.py."""
    key = signing_key("whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")  # split: it is public, not a leak
    headers = signed_headers(key, "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}')
    assert headers == {
        "webhook-id": "msg_p5jXN8AQM9LWM0D4loKWxJek",
        "webhook-timestamp": "1614265330",
        "webhook-signature": "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE=",
    }


def _event(status="approved") -> bytes:
    return event_body(
        event_id=uuid.UUID(int=1),
        extraction_id=uuid.UUID(int=2),
        version=3,
        status=status,
        doc_type="invoice",
        fields=[
            {"name": n, "value": None if n == "due_date" else v, "confidence": 0.5, "page": 7}
            for n, v in FIELD_VALUES.items()
        ],
    )


def test_the_event_holds_exactly_what_is_promised():
    event = json.loads(_event())
    assert event == {
        "type": "extraction.validated",
        "id": str(uuid.UUID(int=1)),
        "data": {
            "extraction_id": str(uuid.UUID(int=2)),
            "version": 3,
            "status": "approved",
            "document_type": "invoice",
            "fields": {**FIELD_VALUES, "due_date": None},
        },
    }
    assert event["data"]["fields"]["total"] == "1240.00"  # a string, as it is stored
    assert tuple(event["data"]["fields"]) == FIELD_NAMES


@pytest.mark.parametrize("status", sorted(set(ExtractionStatus) - set(PUSHED)))
def test_no_event_can_be_made_of_an_unchecked_extraction(status):
    assert status in ("needs_review", "rejected")
    with pytest.raises(ValueError):
        _event(status)


def test_the_pauses_grow_and_last_about_a_day():
    assert list(RETRY_AFTER) == sorted(set(RETRY_AFTER))
    assert timedelta(hours=22) < sum(RETRY_AFTER, timedelta()) < timedelta(hours=26)


def test_the_receiver_example_accepts_the_genuine_request_once():
    body = _event()
    headers = signed_headers(signing_key(SECRET), str(uuid.UUID(int=1)), 1_800_000_000, body)
    seen: set[str] = set()
    event = receiver_example.handle(headers, body, SECRET, seen, now=1_800_000_100)
    assert event["data"]["fields"]["total"] == "1240.00"
    assert receiver_example.handle(headers, body, SECRET, seen, now=1_800_000_200) is None
    rotated = {**headers, "webhook-signature": f"v1,b2xk {headers['webhook-signature']}"}
    assert receiver_example.verify(rotated, body, SECRET, now=1_800_000_000) == event


@pytest.mark.parametrize(
    "change", ["body", "id", "timestamp", "secret", "old", "future", "missing", "number"]
)
def test_the_receiver_example_refuses_anything_else(change):
    body, secret, now = _event(), SECRET, 1_800_000_000
    headers = signed_headers(signing_key(SECRET), "e1", now, body)
    if change == "body":
        body = body.replace(b"1240.00", b"9240.00")
    elif change == "id":
        headers["webhook-id"] = "e2"
    elif change == "timestamp":
        headers["webhook-timestamp"] = str(now + 1)
    elif change == "secret":
        secret = "whsec_" + base64.b64encode(b"x" * 32).decode()
    elif change == "missing":
        del headers["webhook-signature"]
    elif change == "number":
        headers["webhook-timestamp"] = "soon"
    else:
        now += 301 if change == "old" else -301
    with pytest.raises(receiver_example.NotGenuine):
        receiver_example.verify(headers, body, secret, now=now)


# --- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        *({k: v for k, v in ENV.items() if k != left_out} for left_out in ENV),
        {**ENV, "EXTRACTION_WEBHOOK_SECRET": "whsec_c2hvcnQtdmFsdWU="},
        {**ENV, "EXTRACTION_WEBHOOK_SECRET": SECRET.removeprefix("whsec_")},
        {**ENV, "EXTRACTION_WEBHOOK_SECRET": "whsec_" + base64.b64encode(b"k" * 65).decode()},
        {**ENV, "EXTRACTION_WEBHOOK_SECRET": "whsec_not*base64*not*base64*not*base64*xx"},
        {**ENV, "EXTRACTION_WEBHOOK_ORG_ID": "Not An Org"},
        {**ENV, "EXTRACTION_WEBHOOK_URL": "http://hooks.receiver.example/private-path-token"},
        {
            **ENV,
            "EXTRACTION_WEBHOOK_URL": "http://localhost:9000/private-path-token",
            "APP_ENV": "production",
        },
    ],
)
def test_half_or_wrongly_set_up_is_a_start_error_that_shows_no_value(env):
    with pytest.raises(ValueError, match="webhook settings are incomplete|EXTRACTION_WEBHOOK_") as caught:
        Settings.from_env(env)
    said = str(caught.value)
    for value in (*SECRETS, env.get("EXTRACTION_WEBHOOK_SECRET", SECRET), "private-path-token"):
        assert value not in said


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@receiver.example/x",
        "https://user@receiver.example/x",
        "https://receiver.example/x#part",
        "https:///x",
        "https://receiver.example:port/x",
        "https://receiver.example\\@other.example/",
        "https://receiver.example/a b",
        "https://receiver.example/\n",
        "http://127.0.0.1.receiver.example/",
        "http://10.0.0.5/",
        "ftp://localhost/",
        "receiver.example",
    ],
)
def test_addresses_that_are_refused(url):
    with pytest.raises(ValueError) as caught:
        webhook_host(url, production=False)
    assert "receiver.example" not in str(caught.value)


def test_addresses_that_are_allowed():
    assert webhook_host(URL, production=True) == "hooks.receiver.example"
    for local in ("http://localhost:9000/x", "http://127.0.0.1/x", "http://[::1]:9000/x"):
        assert webhook_host(local, production=False)
        with pytest.raises(ValueError):
            webhook_host(local, production=True)


def test_settings_show_neither_the_secret_nor_the_address():
    settings = Settings.from_env(ENV)
    shown = (
        repr(settings) + repr(settings.extraction_webhook) + repr(WebhookClient(settings.extraction_webhook))
    )
    assert not any(s in shown for s in SECRETS)
    assert settings.pushes(ORG) and not settings.pushes(OTHER_ORG)
    assert not Settings.from_env({}).pushes(ORG)


def test_the_public_demo_pushes_nothing_and_has_no_route():
    demo = Settings.from_env({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40})
    assert demo.extraction_webhook is None and not demo.pushes(ORG)
    assert not any("delivery" in path for path in create_app(demo).openapi()["paths"])
    assert any("delivery" in path for path in create_app(Settings.from_env(ENV)).openapi()["paths"])


# --- the outbox -----------------------------------------------------------------------------------


def test_a_checked_document_is_queued_and_a_doubtful_one_is_not(box):
    with box.session() as s:
        good = store(s)
        x = extraction_service.extract_document(s, clean(), org_id=ORG, document_id=good, push=True)
        doubtful = store(s, 2, content=b"%PDF-1.4 other")
        unclear = FakeOcrBackend(page(1, *INVOICE[:2]))
        y = extraction_service.extract_document(s, unclear, org_id=ORG, document_id=doubtful, push=True)
        assert (x.status, y.status) == ("validated", "needs_review")
    row = box.row()
    assert (row.extraction_id, row.extraction_version, row.extraction_status) == (x.id, 1, "validated")
    assert (row.state, row.attempts, row.version) == ("pending", 0, 1)
    assert [a.payload.get("push_queued") for a in box.audit("extraction.create")] == [True, None]


@pytest.mark.parametrize(
    ("action", "extra", "status"),
    [
        ("approve", {}, "approved"),
        ("correct", {"fields": {"total": "99.00"}, "doc_type": None}, "corrected"),
        ("reject", {"reason": "not ours"}, None),
    ],
)
def test_each_decision_queues_one_row_or_none(box, action, extra, status):
    x = box.add()
    assert box.act(action, x, **extra).changed
    assert not box.act(action, x, **extra).changed  # pressed twice
    assert [(r.extraction_version, r.extraction_status) for r in box.rows()] == (
        [(2, status)] if status else []
    )


def test_a_reopened_extraction_sends_its_new_version_only_after_a_new_decision(box):
    x = box.add(status="validated", issues=())
    box.act("reopen", x)
    assert box.rows() == []
    box.act("approve", x, version=2)
    assert [r.extraction_version for r in box.rows()] == [3]


def test_nothing_is_queued_without_a_webhook_and_nothing_older_is_sent_later(box):
    box.act("approve", box.add(), push=False)
    box.add(status="validated", issues=())
    assert box.rows() == [] and box.pusher().tick() == LOOK_EVERY_S
    assert box.receiver.got == []


@pytest.mark.parametrize("fails", ["the audit row", "the delivery"])
def test_a_rollback_leaves_no_row_and_no_decision(box, monkeypatch, fails):
    def broken(*args, **kwargs):
        raise RuntimeError("lost")

    x = box.add()
    with box.session() as s:
        document = store(s)
    monkeypatch.setattr(review, "record" if fails == "the audit row" else "queue_push", broken)
    monkeypatch.setattr(extraction_service, "record" if fails == "the audit row" else "queue_push", broken)
    with pytest.raises(RuntimeError):
        box.act("approve", x)
    with pytest.raises(RuntimeError), box.session() as s:
        extraction_service.extract_document(s, clean(), org_id=ORG, document_id=document, push=True)
    assert box.rows() == []
    with box.session(box.owner) as s:
        assert [(e.id, e.status) for e in s.scalars(select(Extraction))] == [(x.id, "needs_review")]


def test_the_row_holds_no_value():
    """The columns are ids, states, counts and times: there is nowhere to put a field value."""
    assert {c.name for c in ExtractionDelivery.__table__.columns} == {
        *("id", "org_id", "extraction_id", "extraction_version", "extraction_status", "state", "attempts"),
        *("next_attempt_at", "claimed_at", "last_attempt_at", "http_status", "error_code", "version"),
        "created_at",
    }


def test_the_extract_command_queues_for_the_webhooks_org_only(box, monkeypatch):
    for name, value in {**ENV, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(extract_cli, "make_sessionmaker", lambda engine: box.app)
    monkeypatch.setattr(extract_cli, "TesseractBackend", lambda psm: clean())
    for org in (ORG, OTHER_ORG):
        with box.session(org=org) as s:
            store(s, org=org)
        extract_cli.main(["--org", org])
    assert len(box.rows()) == 1 and box.rows(OTHER_ORG) == []


# --- delivering -----------------------------------------------------------------------------------


def test_a_delivery_is_sent_once_with_the_current_values(box):
    x = box.queued()
    pusher = box.pusher()
    assert pusher.tick() == 0.0 and pusher.tick() == LOOK_EVERY_S
    row = box.row()
    [(event_id, event)] = box.receiver.got
    assert event_id == row.id and event["id"] == str(row.id)
    assert event["data"]["extraction_id"] == str(x.id) and event["data"]["version"] == 2
    assert event["data"]["fields"] == FIELD_VALUES
    assert (row.state, row.attempts, row.http_status, row.claimed_at) == ("delivered", 1, 200, None)
    assert box.outcomes() == [(1, "delivered")]


def test_no_transaction_is_open_during_the_call(box):
    box.queued()
    seen = []

    def another_writer():
        seen.append(box.row().state)  # the claim is committed
        box.act("approve", box.add())  # and nothing waits for a lock

    box.receiver.during = another_writer
    box.pusher().tick()
    assert seen == ["sending"]


@pytest.mark.parametrize("change", ["reopen", "status alone"])
@pytest.mark.parametrize("when", ["before the claim", "after the claim"])
def test_an_extraction_that_changed_is_not_sent(box, monkeypatch, change, when):
    x = box.add(status="validated", issues=())
    with box.session() as s:
        service.queue_push(s, org_id=ORG, extraction_id=x.id, version=1, status="validated", now=NOW)
        s.commit()

    def apply():
        if change == "reopen":
            box.act("reopen", x)
        else:
            with box.session(box.owner) as s:
                s.get(Extraction, x.id).status = "rejected"
                s.commit()

    if when == "before the claim":
        apply()
    else:
        real = pusher_module.claim_next

        def claimed_then_changed(*args):
            claim = real(*args)
            apply()
            return claim

        monkeypatch.setattr(pusher_module, "claim_next", claimed_then_changed)
    box.pusher().tick()
    row = box.row()
    assert box.receiver.got == [] and (row.state, row.attempts) == ("cancelled", 0)
    [audit] = box.audit()
    assert audit.action == "push.cancelled"
    assert details(audit.action, audit.payload) == {"extraction_version": 1, "attempts": 0}


FAILURES = {
    "redirect": PushResult(http_status=302),
    "4xx": PushResult(http_status=410),
    "5xx": PushResult(http_status=503),
    "timeout": PushResult(error=PushError.TIMEOUT),
}


@pytest.mark.parametrize("name", FAILURES)
def test_every_failure_is_retried_with_growing_pauses_until_failed(box, name):
    box.queued()
    box.receiver.answer = FAILURES[name]
    pusher, start = box.pusher(), box.now
    made = []
    while box.row().state != "failed":
        if pusher.tick() == 0.0:
            made.append(box.now - start)
        else:
            box.now += timedelta(seconds=LOOK_EVERY_S)
            if (due := service.utc(box.row().next_attempt_at)) > box.now:
                box.now = due
    pauses = [b - a for a, b in zip(made, made[1:], strict=False)]
    assert pauses == list(RETRY_AFTER) and len(made) == MAX_ATTEMPTS
    assert len({event_id for event_id, _ in box.receiver.got}) == 1  # the same id every time
    assert box.outcomes() == [
        *((n, "will_retry") for n in range(1, MAX_ATTEMPTS)),
        (MAX_ATTEMPTS, "failed"),
    ]
    ended = box.audit()[-1]
    assert (ended.action, ended.payload["attempts"]) == ("push.failed", MAX_ATTEMPTS)
    shown = details("push.attempt", box.audit("push.attempt")[0].payload)
    wanted = FAILURES[name]
    assert shown["attempt"] == 1 and shown["outcome"] == "will_retry"
    assert (shown.get("http_status"), shown.get("error_code")) == (wanted.http_status, wanted.error)
    box.now += timedelta(days=30)
    assert pusher.tick() == LOOK_EVERY_S  # the end


def test_a_failing_delivery_does_not_hold_up_the_others(box):
    first, second = box.queued(), box.queued()
    box.receiver.answers = [DOWN]
    pusher = box.pusher()
    assert [pusher.tick(), pusher.tick()] == [0.0, 0.0]
    states = {r.extraction_id: r.state for r in box.rows()}
    assert sorted(states.values()) == ["delivered", "pending"] and set(states) == {first.id, second.id}


def test_a_failing_webhook_does_not_stop_triage_or_queued_replies(box):
    _seed(box.owner, 1, 2)
    box.queued(), box.queued()
    box.receiver.answer = PushResult(error=PushError.TIMEOUT)
    replies = []
    run = Run(box.app, push=box.pusher().tick, dispatch=lambda: replies.append(1) or LOOK_EVERY_S)
    run.steps(2)
    assert set(_statuses(box.owner).values()) >= {"drafted"}
    assert len(replies) == 2 and len(box.receiver.got) == 2
    with box.session(box.owner) as s:
        drafted = s.scalars(select(AuditLog.id).where(AuditLog.action == "draft.create")).all()
    assert len(drafted) == 2


def test_a_broken_database_pauses_this_step_only(box, monkeypatch):
    def broken(*args):
        raise ConnectionError(URL)

    _seed(box.owner, 1)
    monkeypatch.setattr(pusher_module, "claim_next", broken)
    run = Run(box.app, push=box.pusher().tick)
    run.step()
    assert "drafted" in _statuses(box.owner).values()
    assert box.lines == ["extraction webhook paused error=ConnectionError; retrying"]


def test_a_crash_after_the_claim_is_tried_again_after_the_lease(box):
    box.queued()

    class Killed(BaseException):
        pass

    def die():
        raise Killed

    box.receiver.during = die
    with pytest.raises(Killed):
        box.pusher().tick()
    assert box.row().state == "sending"

    box.receiver.during = lambda: None
    box.now += LEASE - timedelta(seconds=1)
    assert box.pusher().tick() == LOOK_EVERY_S
    box.now += timedelta(seconds=1)
    assert box.pusher().tick() == 0.0
    first, second = box.receiver.got  # it may have arrived both times, with the same id
    assert first == second
    assert box.outcomes() == [(1, "unknown"), (2, "delivered")]
    assert box.audit()[0].payload["error_code"] == "worker_stopped"
    assert (box.row().state, box.row().attempts) == ("delivered", 2)


def test_a_crash_in_the_last_attempt_is_tried_again_too(box):
    box.queued()
    with box.session(box.owner) as s:
        row = s.scalar(select(ExtractionDelivery))
        row.state, row.attempts, row.claimed_at = "sending", MAX_ATTEMPTS, NOW - LEASE
        s.commit()
    box.receiver.answer = DOWN
    box.pusher().tick()
    assert (box.row().state, box.row().attempts) == ("failed", MAX_ATTEMPTS + 1)


def test_a_worker_that_comes_back_after_its_lease_changes_nothing(box):
    box.queued()
    slow = box.pusher()

    def another_worker_takes_over():
        box.receiver.during = lambda: None
        box.now += LEASE
        box.pusher().tick()

    box.receiver.answers = [OK, DOWN]  # the second worker's, then the first one's late answer
    box.receiver.during = another_worker_takes_over
    slow.tick()
    assert box.row().state == "delivered" and box.outcomes() == [(1, "unknown"), (2, "delivered")]
    assert "the claim had run out" in box.lines[-1]


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_at_once_send_each_delivery_once(box):
    wanted = {box.queued().id for _ in range(12)}
    start = threading.Barrier(2, timeout=20)
    receivers = [Receiver(), Receiver()]
    errors = []

    def work(receiver):
        try:
            pusher = box.pusher(receiver)
            start.wait()
            while pusher.tick() == 0.0:
                pass
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(r,)) for r in receivers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    sent = [event["data"]["extraction_id"] for r in receivers for _, event in r.got]
    assert errors == [] and sorted(sent) == sorted(map(str, wanted))
    assert {(r.state, r.attempts) for r in box.rows()} == {("delivered", 1)}


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_that_chose_the_same_row_make_one_claim(box, monkeypatch):
    """Both have read the row before either writes."""
    box.queued()
    both_read, real = threading.Barrier(2, timeout=20), service._write
    waited = threading.local()

    def write(*args, **kwargs):
        if not getattr(waited, "done", False):
            waited.done = True
            both_read.wait()
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "_write", write)
    claims = []

    def work():
        with box.session() as s:
            claims.append(service.claim_next(s, ORG, NOW))

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(claims) == 2 and len([c for c in claims if c]) == 1
    assert box.row().attempts == 1


def test_one_orgs_worker_never_touches_another_org(box):
    box.queued(OTHER_ORG)
    assert box.pusher().tick() == LOOK_EVERY_S
    assert box.receiver.got == [] and box.row(OTHER_ORG).state == "pending"


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_the_database_hides_another_orgs_deliveries_from_inbox_app(box):
    """Without any org in the query, as inbox_app."""
    box.queued()
    box.queued(OTHER_ORG)
    with box.session() as s:
        assert [d.org_id for d in s.scalars(select(ExtractionDelivery))] == [ORG]
        assert s.query(ExtractionDelivery).update({"attempts": 9}) == 1
        s.rollback()


# --- the HTTP call, against a server on this machine ----------------------------------------------


def only_this_machine(monkeypatch):
    """Connections to this machine are allowed, and to nowhere else."""
    original = _real_connect()

    def loopback_only(self, address):
        if address[0] != "127.0.0.1":
            raise RuntimeError("network access in tests is not allowed")
        return original(self, address)

    def create_connection(address, timeout=None, source_address=None, **kw):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(address)
        return s

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "create_connection", create_connection)


@pytest.fixture
def loopback(monkeypatch):
    """A real HTTP server."""
    only_this_machine(monkeypatch)

    class Handler(BaseHTTPRequestHandler):
        requests: list = []
        status, location, drip = 200, None, False

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            headers = {k.lower(): v for k, v in self.headers.items()}
            self.requests.append((self.path, headers, body))
            if self.drip:  # a byte now and then, so that no single read ever times out
                try:
                    for byte in b"HTTP/1.1 200 OK\r\n" + b"x-slow: 1\r\n" * 50:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.1)
                except OSError:
                    pass
                return
            self.send_response(self.status)
            if self.location:
                self.send_header("Location", self.location)
            self.end_headers()
            self.wfile.write(b"a body that nobody reads")

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield Handler, f"http://127.0.0.1:{server.server_port}/private-path-token"
    server.shutdown()
    server.server_close()


def _real_connect():
    import _socket

    return _socket.socket.connect


def _client(url, **kw) -> WebhookClient:
    return WebhookClient(ExtractionWebhook(url=url, secret=SECRET, org_id=ORG, host="127.0.0.1"), **kw)


def test_the_request_is_one_that_the_receiver_example_accepts(loopback, box, caplog):
    handler, url = loopback
    box.queued()
    with caplog.at_level(logging.DEBUG):
        box.pusher(_client(url)).tick()
    [(path, headers, body)] = handler.requests
    assert path == "/private-path-token" and headers["content-type"] == "application/json"
    event = receiver_example.verify(headers, body, SECRET)
    assert headers["webhook-id"] == event["id"] == str(box.row().id)
    assert event["data"]["fields"] == FIELD_VALUES and box.row().state == "delivered"
    assert "a body that nobody reads" not in caplog.text


@pytest.mark.parametrize("status", [200, 202, 204, 299, 301, 302, 307, 308, 400, 410, 429, 500, 503])
def test_only_2xx_is_success_and_a_redirect_is_not_followed(loopback, status):
    handler, url = loopback
    handler.status, handler.requests = status, []
    handler.location = url + "/elsewhere" if 300 <= status < 400 else None
    result = _client(url).deliver(uuid.uuid4(), b"{}")
    assert result == PushResult(http_status=status) and result.delivered == (status < 300)
    assert len(handler.requests) == 1


def test_the_time_limit_is_for_the_whole_attempt(loopback):
    handler, url = loopback
    handler.drip = True
    started = time.monotonic()
    result = _client(url, timeout_s=1.0).deliver(uuid.uuid4(), b"{}")
    handler.drip = False
    assert result == PushResult(error=PushError.TIMEOUT) and time.monotonic() - started < 4


def test_nobody_listening_is_a_failed_connection(loopback):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    result = _client(f"http://127.0.0.1:{free}/private-path-token").deliver(uuid.uuid4(), b"{}")
    assert result == PushResult(error=PushError.CONNECT_FAILED)


def test_any_other_error_is_a_word_from_a_fixed_list():
    def transport():
        raise OSError(URL)

    assert _client(URL, transport=transport).deliver(uuid.uuid4(), b"{}") == PushResult(
        error=PushError.UNEXPECTED
    )


def test_no_value_secret_or_address_in_logs_audit_or_output(loopback, box, caplog):
    handler, url = loopback
    box.queued(), box.queued()
    handler.status = 500
    with caplog.at_level(logging.DEBUG):
        box.pusher(_client(url)).tick()
        box.pusher(_client(url.replace("127.0.0.1:", "127.0.0.1:1"))).tick()
    written = (
        str([(a.actor, a.entity, a.payload) for a in box.audit("")]) + "\n".join(box.lines) + caplog.text
    )
    assert "webhook attempt=1 will_retry (500)" in written
    for value in (*SECRETS, *(v for v in FIELD_VALUES.values() if v != "USD"), "whsec_", "invoice.pdf"):
        assert value not in written


# --- the worker command ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "args", "said"),
    [
        ({}, ["--org", ORG], "needs the EXTRACTION_WEBHOOK_"),
        (ENV, ["--org", OTHER_ORG], "is another org than --org"),
        (
            {**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40},
            ["--org", ORG],
            "refused with DEMO_MODE=true",
        ),
    ],
)
def test_the_worker_refuses_to_start_if_it_could_not_push(monkeypatch, env, args, said):
    for name, value in {**env, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=said):
        worker_cli.main([*args, "--push-extractions"])


@pytest.mark.parametrize("flag", [True, False])
def test_the_flag_turns_it_on_and_the_first_line_shows_only_the_host(monkeypatch, capsys, flag):
    for name, value in {**ENV, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    made = {}

    class Stopped:
        def __init__(self, *args, **kw):
            made.update(kw)

        def run(self, stop):
            pass

    monkeypatch.setattr(worker_cli, "Worker", Stopped)
    monkeypatch.setattr(worker_cli, "_stop_on_signals", lambda stop: None)
    worker_cli.main(["--org", ORG, *(["--push-extractions"] if flag else [])])
    out = capsys.readouterr().out
    assert (made["push"] is not None) is flag
    assert f"push_extractions={'on host=hooks.receiver.example' if flag else 'off'}" in out
    assert not any(s in out for s in SECRETS)


# --- the API --------------------------------------------------------------------------------------


@pytest.fixture
def site(world, app_db):  # noqa: F811
    """(client with the webhook set up for acme, box). Ana owns acme, Carol reviews, Ben owns globex."""
    return client_for(app_db[0], Keys(), **ENV), Box(*app_db)


def _approve(client, x, user=ANA):
    return client.post(f"/extractions/{x.id}/approve", json={"expected_version": 1}, headers=bearer(user))


def _get(client, x, user=ANA):
    return client.get(f"/extractions/{x.id}", headers=bearer(user)).json()["delivery"]


def _again(client, x, delivery, user=ANA, **changes):
    body = {"delivery_id": delivery["id"], "expected_version": delivery["version"], **changes}
    return client.post(f"/extractions/{x.id}/delivery/retry", json=body, headers=bearer(user))


def _failed(box) -> Extraction:
    x = box.queued()
    with box.session(box.owner) as s:
        row = s.scalar(select(ExtractionDelivery).where(ExtractionDelivery.extraction_id == x.id))
        row.attempts = MAX_ATTEMPTS - 1
        s.commit()
    box.receiver.answer = DOWN
    box.pusher().tick()
    return x


@pytest.mark.parametrize(("path", "body"), [("approve", {}), ("correct", {"fields": {"total": "5.00"}})])
def test_a_decision_over_http_queues_for_the_webhooks_org_only(site, path, body):
    client, box = site
    mine, theirs = box.add(), box.add(OTHER_ORG)
    for x, user in ((mine, ANA), (theirs, BEN)):
        url = f"/extractions/{x.id}/{path}"
        answer = client.post(url, json={"expected_version": 1, **body}, headers=bearer(user))
        assert answer.status_code == 200
        delivery = answer.json()["extraction"]["delivery"]
        assert (delivery is not None) == (user == ANA)
    assert len(box.rows()) == 1 and box.rows(OTHER_ORG) == []


def test_the_page_sees_state_attempts_times_and_the_host_only(site):
    client, box = site
    x = box.add()
    assert _get(client, x) is None
    _approve(client, x)
    box.receiver.answer = DOWN
    box.pusher().tick()
    answer = client.get(f"/extractions/{x.id}", headers=bearer(ANA))
    shown = answer.json()["delivery"]
    assert {k: shown[k] for k in ("state", "attempts", "http_status", "error_code", "host")} == {
        **{"state": "pending", "attempts": 1, "http_status": 500, "error_code": None},
        "host": "hooks.receiver.example",
    }
    assert shown["last_attempt_at"].startswith("2026-12-09T10:00:00")
    assert shown["next_attempt_at"].startswith("2026-12-09T10:00:30")
    assert not any(s in answer.text for s in SECRETS)


def test_an_owner_sends_a_failed_delivery_again(site):
    client, box = site
    x = _failed(box)
    before = _get(client, x)
    assert (before["state"], before["attempts"], before["may_send_again"]) == ("failed", MAX_ATTEMPTS, True)
    after = _again(client, x, before)
    assert after.status_code == 200
    shown = after.json()["delivery"]
    assert (shown["id"], shown["state"], shown["attempts"]) == (before["id"], "pending", 0)
    assert shown["may_send_again"] is False
    [asked] = box.audit("push.requeued")
    assert asked.actor == f"reviewer:{ANA}"
    assert details(asked.action, asked.payload) == {"extraction_version": 2, "attempts": MAX_ATTEMPTS}

    assert _again(client, x, before).status_code == 409  # the same page, pressed twice
    box.receiver.answer = OK
    box.pusher().tick()
    assert box.row().state == "delivered"
    assert {event_id for event_id, _ in box.receiver.got} == {uuid.UUID(before["id"])}


def test_who_may_send_again(site, app_db):
    client, box = site
    x = _failed(box)
    failed = _get(client, x)
    assert _get(client, x, CAROL)["may_send_again"] is False
    assert _again(client, x, failed, CAROL).status_code == 403
    assert _again(client, x, failed, BEN).status_code == 404  # another org's owner
    url = f"/extractions/{x.id}/delivery/retry"
    assert client.post(url, json={}).status_code == 401
    without = client_for(app_db[0], Keys())
    assert _get(without, x)["host"] is None and _get(without, x)["may_send_again"] is False
    assert _again(without, x, failed).status_code == 409
    assert box.row().state == "failed" and box.audit("push.requeued") == []


@pytest.mark.parametrize("change", ["version", "delivery", "not failed", "rejected since"])
def test_sending_again_needs_the_delivery_as_the_page_showed_it(site, change):
    client, box = site
    x = _failed(box)
    shown, changes = _get(client, x), {}
    if change == "version":
        changes = {"expected_version": shown["version"] - 1}
    elif change == "delivery":
        changes = {"delivery_id": str(uuid.uuid4())}
    else:
        with box.session(box.owner) as s:
            if change == "not failed":
                s.scalar(select(ExtractionDelivery)).state = "delivered"
            else:
                s.get(Extraction, x.id).status = "rejected"
            s.commit()
    assert _again(client, x, shown, **changes).status_code == 409
    assert box.audit("push.requeued") == []


def test_sending_again_meets_another_write(box, monkeypatch):
    """Both had read the failed row: the second one changes nothing."""
    x = _failed(box)
    row, real = box.row(), service._write

    def too_late(session, *args, **kwargs):
        monkeypatch.setattr(service, "_write", real)
        return False

    monkeypatch.setattr(service, "_write", too_late)
    args = {"org_id": ORG, "extraction_id": x.id, "delivery_id": row.id, "expected_version": row.version}
    with pytest.raises(Conflict), box.session() as s:
        service.send_again(s, **args, actor=REVIEWER, now=NOW)
    with pytest.raises(NotFound), box.session(org=OTHER_ORG) as s:
        service.send_again(s, **{**args, "org_id": OTHER_ORG}, actor=REVIEWER, now=NOW)
    assert box.row().state == "failed" and box.audit("push.requeued") == []


def test_the_orgs_pause_does_not_stop_it(box):
    from tests.test_automation import pause_org

    pause_org(box)
    box.queued()
    box.pusher().tick()
    assert box.row().state == "delivered"


def test_a_document_is_never_part_of_a_delivery(box):
    box.queued()
    box.pusher().tick()
    with box.session(box.owner) as s:
        document = s.scalar(select(Document))
    [(_, event)] = box.receiver.got
    assert str(document.id) not in json.dumps(event) and "invoice.pdf" not in json.dumps(event)
