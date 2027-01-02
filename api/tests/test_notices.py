"""Notices to our own members (task 2.15, ADR 0047): rules, settings, outbox, worker, Resend and API.

On Postgres the app connects as inbox_app, under row level security. Resend is a stand-in or a local
server; nothing outside this computer is called. Synthetic data only."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import stripe
from sqlalchemy import select, text

from app.api.billing import get_payments
from app.cli import worker as worker_cli
from app.config import NoticeSettings, Settings
from app.db.models import AuditLog, Member, Notice, NoticeSetting, StripeEvent, Subscription, Task
from app.db.org import bind_org
from app.domain.audit_view import details
from app.domain.notices import (
    DAILY_BUDGET,
    LEASE,
    MAX_ATTEMPTS,
    MIN_GAP_S,
    RETRY_AFTER,
    DigestCounts,
    Email,
    NoticeError,
    NoticeKind,
    NoticeResult,
    NoticeType,
    _email,
    is_address,
    is_sender,
    render,
)
from app.main import create_app
from app.notices.client import ResendClient
from app.notices.sender import LOOK_EVERY_S, LOOK_WHILE_FULL_S, NoticeSender
from app.payments.stripe_gateway import verify_event
from app.services import notices as service
from app.services.worker import Worker
from tests.demo_factories import fill_org
from tests.factories import NOW, ORG, OTHER_ORG, add_draft, add_extraction
from tests.pg import needs_postgres
from tests.signin import ANA, BEN, Keys, bearer, client_for
from tests.test_automation import CAROL, world  # noqa: F401
from tests.test_extraction_push import loopback  # noqa: F401
from tests.test_worker import FlakyLLM, _deps, _seed, _statuses

KEY = "re_made_up_for_tests_only"
SENDER = "AI Inbox <notices@inbox.example.com>"
BASE = "https://inbox.example.com"
ENV = {
    "RESEND_API_KEY": KEY,
    "NOTICE_FROM": SENDER,
    "DIGEST_HOUR_UTC": "10",  # the hour of NOW
    "APP_BASE_URL": BASE,
}
STRIPE_SECRET = "whsec_test_only"
STRIPE = {
    "STRIPE_SECRET_KEY": "sk_test_x",
    "STRIPE_WEBHOOK_SECRET": STRIPE_SECRET,
    "STRIPE_PRICE_PRO": "price_x",
}
ADDRESS = {ANA: "ana@members.example.com", BEN: "ben@members.example.com", CAROL: "carol@members.example.com"}
OK = NoticeResult(http_status=200)
DOWN = NoticeResult(http_status=500)
postgres_only = pytest.mark.parametrize("app_db", ["postgres"], indirect=True)


class Resend:
    """Stands in for the HTTP client: answers what it is told, and keeps what it got."""

    def __init__(self, *answers: NoticeResult) -> None:
        self.answers, self.answer = list(answers), OK
        self.got: list[tuple[uuid.UUID, str, Email]] = []
        self.during = lambda: None

    def deliver(self, notice_id, member_address, email):
        self.got.append((notice_id, member_address, email))
        self.during()
        return self.answers.pop(0) if self.answers else self.answer

    @property
    def to(self) -> list[str]:
        return [address for _, address, _ in self.got]


class Box:
    def __init__(self, app, owner) -> None:
        self.app, self.owner = app, owner
        self.now, self.clock = NOW, 1000.0
        self.lines: list[str] = []
        self.resend = Resend()

    def session(self, factory=None, org=ORG):
        s = (factory or self.app)()
        bind_org(s, org)
        return s

    def want(self, kind, on=True, user=ANA, org=ORG, address=None) -> None:
        with self.session(org=org) as s:
            member = service._member(s, org, user)
            service.set_notice(
                s, member=member, kind=NoticeKind(kind), on=on, address=address or ADDRESS[user], now=self.now
            )

    def invoice(self, invoice_id="in_1", notice=NoticeType.INVOICE_PAID, attempt=1, org=ORG) -> int:
        with self.session(org=org) as s:
            added = service.queue_invoice_notices(
                s, org_id=org, notice=notice, invoice_id=invoice_id, attempt=attempt, now=self.now
            )
            s.commit()
            return added

    def task(self, org=ORG) -> None:
        """Something for a digest to report."""
        with self.session(self.owner, org) as s:
            s.add(Task(org_id=org, kind="todo", title="Call Maria Lopez back", created_by="r"))
            s.commit()

    def worker(self, client=None, org=ORG, hour=10) -> NoticeSender:
        return NoticeSender(
            self.app,
            client or self.resend,
            org_id=org,
            base_url=BASE,
            digest_hour=hour,
            now=lambda: self.now,
            clock=lambda: self.clock,
            log=self.lines.append,
        )

    def run(self, worker=None) -> None:
        """Ticks until there is nothing more to do now."""
        worker = worker or self.worker()
        while (wait := worker.tick()) <= MIN_GAP_S:
            self.clock += wait
        self.clock += wait

    def rows(self, org=ORG) -> list[Notice]:
        with self.session(self.owner, org) as s:
            query = select(Notice).where(Notice.org_id == org)
            return list(s.scalars(query.order_by(Notice.created_at, Notice.id)))

    def row(self, org=ORG) -> Notice:
        [row] = self.rows(org)
        return row

    def audit(self, prefix="notice.", org=ORG) -> list[AuditLog]:
        with self.session(self.owner, org) as s:
            query = select(AuditLog).where(AuditLog.org_id == org, AuditLog.action.startswith(prefix))
            return list(s.scalars(query.order_by(AuditLog.created_at)))

    def outcomes(self) -> list[tuple]:
        return [(a.payload["attempt"], a.payload["outcome"]) for a in self.audit("notice.attempt")]

    def reasons(self) -> list[str]:
        return [a.payload["cancel_reason"] for a in self.audit("notice.cancelled")]

    def remove(self, user=ANA, org=ORG) -> None:
        """As the operator does it: the member's row goes."""
        with self.session(self.owner, org) as s:
            if s.get_bind().dialect.name == "sqlite":  # it cascades only if a connection asks for it
                s.execute(NoticeSetting.__table__.delete().where(NoticeSetting.user_id == user))
            s.execute(Member.__table__.delete().where(Member.user_id == user))
            s.commit()


@pytest.fixture
def box(app_db, world):  # noqa: F811
    """Ana owns acme, Carol reviews for it, Ben owns globex."""
    return Box(*app_db)


# --- the texts ------------------------------------------------------------------------------------

COUNTS = DigestCounts(drafts=1, extractions=2, tasks=3, failed_sends=4)
EVERY_EMAIL = [render(t, BASE, COUNTS) for t in NoticeType]


@pytest.mark.parametrize("email", EVERY_EMAIL, ids=list(NoticeType))
def test_every_email_says_why_it_came_and_where_to_turn_it_off(email):
    for body in (email.text, email.html):
        assert "You get this email because you" in body and f"{BASE}/notices" in body
    # Nothing is loaded from anywhere, and nothing is tracked.
    assert not any(tag in email.html for tag in ("<img", "src=", "<link", "<script", "<style", "url("))
    links = {part.split('"')[0] for part in email.html.split('href="')[1:]}
    assert links and all(link.startswith(BASE) and "?" not in link for link in links)


def test_the_digest_is_counts_and_links_and_leaves_out_what_is_zero():
    full = render(NoticeType.DIGEST, BASE + "/", COUNTS).text
    for line in (
        f"- 1 draft waits for review: {BASE}/",
        f"- 2 extractions to check: {BASE}/extractions",
        f"- 3 open tasks: {BASE}/tasks",
        f"- 4 replies were not sent: {BASE}/",
    ):
        assert line in full.splitlines()
    assert "0 " not in render(NoticeType.DIGEST, BASE, DigestCounts(tasks=1)).text
    with pytest.raises(ValueError):
        render(NoticeType.DIGEST, BASE, DigestCounts())


def test_hostile_text_is_escaped_wherever_it_stands():
    evil = '"><script>alert(1)</script><a href="https://evil.example'
    email = _email(evil, evil, [(evil, evil)], evil, (evil, evil))
    assert "<script" not in email.html and 'href="https://evil' not in email.html
    assert email.html.count("&lt;script&gt;") == 7
    hostile_base = render(NoticeType.DIGEST, 'https://inbox.example.com/"><script>x</script>', COUNTS)
    assert "<script" not in hostile_base.html


def test_addresses():
    for good in ("ana@example.com", "a.b+tag@mail.example.com"):
        assert is_address(good) and is_sender(good) and is_sender(f"AI Inbox <{good}>")
    for bad in (
        *("", "ana", "ana@localhost", "a@b.com,c@d.com", "a@b.com\nBcc: c@d.com", "<a@b.com>", None, 5),
        *("a b@example.com", "a" * 250 + "@example.com"),
    ):
        assert not is_address(bad)
    for bad in ("X <ana>", 'X" <ana@example.com>', "X\r\n <ana@example.com>", "a@b.com <ana@example.com>"):
        assert not is_sender(bad)


# --- the settings of the server -------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        *({k: v for k, v in ENV.items() if k != left_out} for left_out in ENV),
        {**ENV, "RESEND_API_KEY": "sk_made_up_for_tests_only"},
        {**ENV, "NOTICE_FROM": "notices"},
        *({**ENV, "DIGEST_HOUR_UTC": hour} for hour in ("24", "-1", "8.5", "morning")),
    ],
)
def test_half_or_wrongly_set_up_is_a_start_error_that_shows_no_value(env):
    with pytest.raises(ValueError, match="RESEND_API_KEY|NOTICE_FROM|DIGEST_HOUR_UTC|APP_BASE_URL") as caught:
        Settings.from_env(env)
    assert "made_up" not in str(caught.value) and "@" not in str(caught.value)


def test_settings_show_neither_the_key_nor_the_sender():
    settings = Settings.from_env(ENV)
    shown = repr(settings) + repr(settings.notices) + repr(ResendClient(settings.notices))
    assert "made_up" not in shown and "@" not in shown
    assert settings.notices.digest_hour == 10 and Settings.from_env({"APP_BASE_URL": BASE}).notices is None


def test_the_public_demo_sends_nothing_and_has_no_route():
    demo = Settings.from_env({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40})
    assert demo.notices is None
    assert not any("notices" in path for path in create_app(demo).openapi()["paths"])
    assert "/notices" in create_app(Settings.from_env(ENV)).openapi()["paths"]


# --- a member's setting ---------------------------------------------------------------------------


def _settings(box, org=ORG) -> list[tuple]:
    with box.session(box.owner, org) as s:
        query = select(NoticeSetting).where(NoticeSetting.org_id == org)
        return sorted((r.email or "", r.invoice, r.digest) for r in s.scalars(query))


def test_the_address_is_kept_only_while_a_notice_is_on(box):
    assert _settings(box) == []  # off by default
    box.want("digest", on=False)
    assert _settings(box) == [] and box.audit() == []
    box.want("digest")
    box.want("invoice")
    box.want("digest")  # already so
    box.want("digest", on=False)
    assert _settings(box) == [(ADDRESS[ANA], True, False)]
    box.want("invoice", on=False)
    assert _settings(box) == [("", False, False)]
    changes = [(a.actor, a.payload["kind"], a.payload["on"]) for a in box.audit()]
    me = f"reviewer:{ANA}"
    assert changes == [
        (me, "digest", True),
        (me, "invoice", True),
        (me, "digest", False),
        (me, "invoice", False),
    ]
    assert "@" not in str([(a.entity, a.payload) for a in box.audit()])


def test_a_new_sign_in_address_is_taken_over_when_the_member_says_so(box):
    box.want("digest")
    box.want("digest", address="ana.new@members.example.com")
    assert _settings(box) == [("ana.new@members.example.com", False, True)]
    assert [a.payload["address_changed"] for a in box.audit()] == [False, True]


def test_only_an_owner_turns_invoice_notices_on(box):
    with pytest.raises(service.Refused, match="only an owner"):
        box.want("invoice", user=CAROL)
    box.want("digest", user=CAROL)
    assert _settings(box) == [(ADDRESS[CAROL], False, True)]


# --- the invoice notice ---------------------------------------------------------------------------


def test_owners_who_want_it_get_one_row_and_nobody_else(box):
    assert box.invoice() == 0  # nobody turned it on
    box.want("invoice")
    box.want("digest", user=CAROL)
    box.want("invoice", user=BEN, org=OTHER_ORG)
    assert (box.invoice(), box.invoice()) == (1, 0)  # Stripe may tell the same in two events
    assert box.row().user_id == ANA and box.rows(OTHER_ORG) == []
    assert box.invoice(notice=NoticeType.INVOICE_FAILED) == 1
    assert box.invoice(notice=NoticeType.INVOICE_FAILED, attempt=2) == 1


def test_each_queued_row_is_audited_once(box):
    box.want("invoice"), box.want("digest")
    box.invoice(), box.invoice(), box.task()
    box.run()
    assert sorted(a.payload["type"] for a in box.audit("notice.queued")) == ["digest", "invoice_paid"]


def test_a_row_holds_no_address_and_no_text(box):
    assert {c.name for c in Notice.__table__.columns} == {
        *("id", "org_id", "user_id", "type", "dedupe_key", "state", "attempts", "next_attempt_at"),
        *(
            "expires_at",
            "claimed_at",
            "last_attempt_at",
            "http_status",
            "error_code",
            "version",
            "created_at",
        ),
    }


def test_a_notice_is_sent_once_to_the_member(box):
    box.want("invoice")
    box.invoice()
    box.run()
    [(notice_id, address, email)] = box.resend.got
    assert address == ADDRESS[ANA] and email == render(NoticeType.INVOICE_PAID, BASE)
    row = box.row()
    assert (row.id, row.state, row.attempts, row.http_status) == (notice_id, "sent", 1, 200)
    box.now += timedelta(days=1)
    box.run(box.worker(hour=3))
    assert len(box.resend.got) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda box: box.want("invoice", on=False), "turned_off"),
        (lambda box: box.remove(), "not_a_member"),
        (lambda box: _role(box, "reviewer"), "not_an_owner"),
        (lambda box: setattr(box, "now", NOW + timedelta(days=3)), "expired"),
    ],
    ids=["turned off", "left", "no longer an owner", "too old"],
)
def test_what_changed_between_queue_and_sending_counts(box, change, reason):
    box.want("invoice")
    box.invoice()
    change(box)
    box.run(box.worker(hour=3))
    assert box.resend.got == [] and box.reasons() == [reason]
    assert (box.row().state, box.row().attempts) == ("cancelled", 0)


def _role(box, role, user=ANA):
    with box.session(box.owner) as s:
        s.execute(Member.__table__.update().where(Member.user_id == user).values(role=role))
        s.commit()


def test_who_left_gets_nothing_more_and_the_address_is_gone(box):
    box.want("digest"), box.want("invoice"), box.want("digest", user=CAROL)
    box.task()
    box.remove()
    assert _settings(box) == [(ADDRESS[CAROL], False, True)]
    assert box.invoice() == 0
    box.run()
    assert box.resend.to == [ADDRESS[CAROL]]


def test_a_member_who_moved_to_another_org_gets_nothing_from_the_old_one(box):
    box.want("invoice")
    box.invoice()
    box.remove()
    with box.session(box.owner, OTHER_ORG) as s:
        s.add(Member(user_id=ANA, org_id=OTHER_ORG, role="owner"))
        s.commit()
    box.want("invoice", org=OTHER_ORG)
    box.run(box.worker(hour=3))
    assert box.resend.got == [] and box.reasons() == ["not_a_member"]


# --- the daily digest -----------------------------------------------------------------------------


def test_the_digest_counts_what_waits_in_this_org(box):
    box.want("digest")
    with box.session(box.owner) as s:
        add_draft(s), add_draft(s), add_draft(s, status="send_failed"), add_draft(s, status="send_unknown")
        add_draft(s, status="sent")
        add_extraction(s, status="needs_review"), add_extraction(s, status="validated")
    box.task(), box.task(OTHER_ORG)
    box.run()
    [(_, address, email)] = box.resend.got
    assert address == ADDRESS[ANA]
    assert email == render(NoticeType.DIGEST, BASE, DigestCounts(2, 1, 1, 2))
    for word in ("Maria", "maria", "order", "Acme", "INV-"):
        assert word not in email.text + email.html + email.subject


def test_one_digest_a_day_at_its_hour_only(box):
    box.want("digest"), box.task()
    worker = box.worker()
    box.now = NOW.replace(hour=9, minute=59)
    box.run(worker)
    assert box.rows() == []
    for minute in (0, 1, 59):
        box.now = NOW.replace(minute=minute)
        box.run(worker), box.run()  # a second worker, or one started again
    assert len(box.resend.got) == 1
    box.now = NOW.replace(hour=11)
    box.want("digest", user=CAROL)  # after the hour: from tomorrow on
    box.run(worker)
    assert len(box.resend.got) == 1
    box.now = NOW + timedelta(days=1)
    box.run(worker)
    assert sorted(box.resend.to[1:]) == [ADDRESS[ANA], ADDRESS[CAROL]]


def test_an_empty_digest_is_not_sent_and_not_made_up_for_later_that_day(box):
    box.want("digest")
    box.run()
    assert box.reasons() == ["nothing_to_report"]
    box.task()
    box.run()
    assert box.resend.got == []
    box.now += timedelta(days=1)
    box.run()
    assert len(box.resend.got) == 1


def test_a_digest_that_failed_before_midnight_is_not_sent_the_next_day(box):
    box.want("digest"), box.task()
    box.now = datetime(2026, 12, 9, 23, 59, 30, tzinfo=UTC)
    box.resend.answers = [DOWN]
    worker = box.worker(hour=23)
    box.run(worker)
    assert box.outcomes() == [(1, "will_retry")]
    box.now += timedelta(minutes=2)
    box.run(worker)
    assert box.reasons() == ["expired"] and len(box.resend.got) == 1
    box.now = datetime(2026, 12, 10, 23, 0, tzinfo=UTC)
    box.run(worker)
    assert [r.state for r in box.rows()] == ["cancelled", "sent"]


# --- failures -------------------------------------------------------------------------------------

FAILURES = {
    "timeout": NoticeResult(error=NoticeError.TIMEOUT),
    "400": NoticeResult(http_status=400),
    "403": NoticeResult(http_status=403),
    "429": NoticeResult(http_status=429, retry_after_s=1),
    "500": DOWN,
}


@pytest.mark.parametrize("name", FAILURES)
def test_every_failure_is_retried_until_failed_with_the_same_key(box, name):
    box.want("invoice"), box.invoice()
    box.resend.answer = FAILURES[name]
    worker = box.worker(hour=3)
    for pause in RETRY_AFTER:
        box.run(worker)
        before = len(box.resend.got)
        box.now += pause - timedelta(seconds=1)
        box.run(worker)
        assert len(box.resend.got) == before
        box.now += timedelta(seconds=1)
    box.run(worker)
    row = box.row()
    assert (row.state, row.attempts) == ("failed", MAX_ATTEMPTS)
    assert len({notice_id for notice_id, _, _ in box.resend.got}) == 1
    assert box.outcomes() == [*((n, "will_retry") for n in range(1, 5)), (5, "failed")]
    box.now += timedelta(days=1)
    box.run(worker)
    assert len(box.resend.got) == MAX_ATTEMPTS


def test_a_longer_retry_after_is_kept(box):
    box.want("invoice"), box.invoice()
    box.resend.answers = [NoticeResult(http_status=429, retry_after_s=600)]
    box.run()
    assert box.row().next_attempt_at.replace(tzinfo=UTC) == NOW + timedelta(seconds=600)


def test_an_attempt_that_had_arrived_is_not_made_again(box):
    """A timeout, then the counts changed: Resend knows the key with another text."""
    box.want("digest"), box.task()
    box.resend.answers = [
        FAILURES["timeout"],
        NoticeResult(http_status=409, error=NoticeError.SENT_BEFORE),
    ]
    box.run()
    box.now += RETRY_AFTER[0]
    box.run()
    assert box.row().state == "unknown" and box.outcomes() == [(1, "will_retry"), (2, "unknown")]


def test_one_bad_notice_does_not_hold_up_the_others(box):
    box.want("digest"), box.want("digest", user=CAROL), box.task()
    box.resend.answers = [FAILURES["400"]]
    box.run()
    assert sorted(r.state for r in box.rows()) == ["pending", "sent"]


def test_failing_notices_do_not_stop_triage_or_the_other_steps(box):
    _seed(box.owner, 1, 2)
    box.want("invoice"), box.invoice()
    box.resend.answer = DOWN
    others = []
    worker = Worker(
        box.app,
        _deps(FlakyLLM()),
        org_id=ORG,
        dispatch=lambda: others.append("reply") or 5.0,
        push=lambda: others.append("webhook") or 5.0,
        notify=box.worker(hour=3).tick,
        log=lambda line: None,
    )
    worker.tick(), worker.tick()
    assert set(_statuses(box.owner).values()) == {"drafted"}
    assert others == ["reply", "webhook"] * 2 and box.outcomes() == [(1, "will_retry")]


def test_a_broken_database_pauses_this_step_only(box, monkeypatch):
    def broken(*args):
        raise RuntimeError("words with ana@members.example.com")

    worker = box.worker()
    with monkeypatch.context() as m:
        m.setattr("app.notices.sender.claim_next", broken)
        assert worker.tick() > 0 and worker.tick() > 0
    assert box.lines == ["notices paused error=RuntimeError; retrying"]


# --- the daily limit ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [NoticeResult(http_status=200, used_today=DAILY_BUDGET), NoticeResult(429, NoticeError.QUOTA)],
    ids=["nearly used up", "refused"],
)
def test_the_daily_limit_stops_all_until_the_next_utc_day(box, answer):
    box.want("invoice")
    box.invoice("in_1"), box.invoice("in_2")
    box.resend.answers = [answer]
    worker = box.worker(hour=3)
    box.run(worker)
    assert len(box.resend.got) == 1 and worker.tick() > MIN_GAP_S
    box.now = NOW.replace(hour=23, minute=59)
    box.clock += LOOK_WHILE_FULL_S
    box.run(worker)
    assert len(box.resend.got) == 1
    box.now = NOW.replace(day=NOW.day + 1, hour=0)
    box.run(worker)
    assert {r.state for r in box.rows()} == {"sent"}


def test_a_new_worker_counts_what_was_sent_before(box, monkeypatch):
    monkeypatch.setattr("app.notices.sender.DAILY_BUDGET", 2)
    box.want("invoice")
    for n in range(3):
        box.invoice(f"in_{n}")
        box.run(box.worker(hour=3))
    assert len(box.resend.got) == 2


def test_requests_keep_a_distance(box):
    box.want("invoice"), box.invoice("in_1"), box.invoice("in_2")
    worker = box.worker(hour=3)
    assert worker.tick() == MIN_GAP_S
    assert worker.tick() > 0 and len(box.resend.got) == 1  # the worker's other steps were quick
    box.clock += MIN_GAP_S
    worker.tick()
    assert len(box.resend.got) == 2


# --- crashes and two workers ----------------------------------------------------------------------


class Crash(BaseException):
    pass


def _crash():
    raise Crash


def test_a_crash_after_the_claim_is_tried_again_after_the_lease(box):
    box.want("invoice"), box.invoice()
    box.resend.during = _crash
    with pytest.raises(Crash):
        box.worker(hour=3).tick()
    box.resend.during = lambda: None
    assert box.row().state == "sending"
    box.now += LEASE - timedelta(seconds=1)
    box.run(box.worker(hour=3))
    assert len(box.resend.got) == 1
    box.now += timedelta(seconds=1)
    box.run(box.worker(hour=3))
    assert box.row().state == "sent" and box.outcomes() == [(1, "unknown"), (2, "sent")]
    assert box.resend.got[0][0] == box.resend.got[1][0]  # the same key, so one email


def test_crashes_end_too(box):
    box.want("invoice"), box.invoice()
    box.resend.during = _crash
    for _ in range(MAX_ATTEMPTS):
        with pytest.raises(Crash):
            box.worker(hour=3).tick()
        box.now += LEASE
    box.run(box.worker(hour=3))
    assert box.row().state == "failed" and len(box.resend.got) == MAX_ATTEMPTS
    assert box.outcomes()[-1] == (MAX_ATTEMPTS, "failed")


def test_a_worker_that_comes_back_after_its_lease_changes_nothing(box):
    box.want("invoice"), box.invoice()

    def another_takes_over():
        box.resend.during = lambda: None
        box.now += LEASE
        box.worker(hour=3).tick()

    box.resend.answers = [OK, DOWN]
    box.resend.during = another_takes_over
    box.worker(hour=3).tick()
    assert box.row().state == "sent" and box.outcomes() == [(1, "unknown"), (2, "sent")]


def test_no_transaction_is_open_during_the_call(box):
    box.want("invoice"), box.invoice()
    made = []

    def factory():
        made.append(box.app())
        return made[-1]

    factory.kw = box.app.kw
    worker = box.worker(hour=3)
    worker._sessions = factory
    seen = []
    box.resend.during = lambda: seen.append([s.in_transaction() for s in made])
    worker.tick()
    assert seen and not any(seen[0])


@needs_postgres
@postgres_only
def test_two_workers_at_once_send_each_notice_once(box):
    """Both also queue the same day's digests."""
    box.want("invoice"), box.want("digest"), box.want("digest", user=CAROL), box.task()
    for n in range(12):
        box.invoice(f"in_{n}")
    start, clients, errors = threading.Barrier(2, timeout=20), [Resend(), Resend()], []

    def work(client):
        try:
            worker = box.worker(client)
            worker._clock = time.monotonic
            worker._resume_at = 0.0
            start.wait()
            while (wait := worker.tick()) <= MIN_GAP_S:
                time.sleep(wait)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    sent = [notice_id for c in clients for notice_id, _, _ in c.got]
    rows = box.rows()
    assert errors == [] and len(rows) == 14 and sorted(sent) == sorted(r.id for r in rows)
    assert {(r.state, r.attempts) for r in rows} == {("sent", 1)}


@needs_postgres
@postgres_only
def test_two_workers_that_chose_the_same_row_make_one_claim(box, monkeypatch):
    box.want("invoice"), box.invoice()
    both_read, real, waited = threading.Barrier(2, timeout=20), service._write, threading.local()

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
    assert len(claims) == 2 and len([c for c in claims if c]) == 1 and box.row().attempts == 1


def test_one_orgs_worker_never_touches_another_org(box):
    box.want("invoice", user=BEN, org=OTHER_ORG), box.want("digest", user=BEN, org=OTHER_ORG)
    box.invoice(org=OTHER_ORG), box.task(OTHER_ORG)
    assert box.worker().tick() == LOOK_EVERY_S
    assert box.resend.got == [] and box.row(OTHER_ORG).state == "pending"


@needs_postgres
@postgres_only
def test_the_database_hides_another_orgs_settings_and_notices_from_inbox_app(box):
    """Without any org in the query, as inbox_app. And nobody can be a member elsewhere by a setting."""
    box.want("invoice"), box.invoice()
    with box.session(org=OTHER_ORG) as s:
        assert s.scalars(select(NoticeSetting)).all() == [] and s.scalars(select(Notice)).all() == []
        for table in ("notice_settings", "notices"):
            assert (
                s.execute(
                    text(
                        f"UPDATE {table} SET updated_at = now()"
                        if table == "notice_settings"
                        else f"UPDATE {table} SET attempts = 9"
                    )
                ).rowcount
                == 0
            )
        s.add(
            NoticeSetting(
                user_id=CAROL,
                org_id=OTHER_ORG,
                email="x@example.com",
                invoice=True,
                digest=False,
                updated_at=NOW,
            )
        )
        with pytest.raises(Exception, match="fk_notice_settings_member"):
            s.flush()


# --- Stripe's events ------------------------------------------------------------------------------


@pytest.fixture
def site(box):
    client = client_for(box.app, Keys(), **ENV, **STRIPE)
    client.app.dependency_overrides[get_payments] = lambda: object()  # an invoice needs no call to Stripe
    with box.session(box.owner) as s:
        s.add(Subscription(org_id=ORG, stripe_customer_id="cus_1", stripe_subscription_id="sub_1"))
        s.commit()
    return client


def _event(event_id="evt_1", kind="invoice.paid", *, invoice="in_1", customer="cus_1", old=False, org=ORG):
    about = {"subscription": "sub_1", "metadata": {"org_id": org}}
    obj = {"id": invoice, "customer": customer, "metadata": {}, "attempt_count": 1}
    obj |= (
        {"subscription": "sub_1", "subscription_details": about}
        if old
        else {"parent": {"type": "subscription_details", "subscription_details": about}}
    )
    event = {"id": event_id, "object": "event", "type": kind, "livemode": False, "data": {"object": obj}}
    return json.dumps(event)


def _post(client, payload, secret=STRIPE_SECRET):
    header = stripe.WebhookSignature.generate_signature_header(payload, secret)
    return client.post("/billing/webhook", content=payload, headers={"Stripe-Signature": header})


@pytest.mark.parametrize("old", [False, True], ids=["new shape", "shape before 2025-03-31"])
def test_a_paid_and_a_failed_invoice_queue_a_notice(site, box, old):
    box.want("invoice")
    assert _post(site, _event("evt_1", old=old)).json() == {"result": "applied"}
    failed = _event("evt_2", "invoice.payment_failed", invoice="in_2", old=old)
    assert _post(site, failed).json() == {"result": "applied"}
    assert sorted(r.type for r in box.rows()) == ["invoice_failed", "invoice_paid"]
    shown = [details(a.action, a.payload) for a in box.audit("billing.invoice")]
    assert shown == [{"status": "paid", "queued": 1}, {"status": "failed", "queued": 1}]


def test_a_repeated_event_queues_nothing_more(site, box):
    box.want("invoice")
    _post(site, _event())
    assert _post(site, _event()).json() == {"result": "duplicate"}
    assert _post(site, _event("evt_2")).json() == {"result": "applied"}  # a second event for the same
    assert len(box.rows()) == 1


def test_the_notice_and_the_event_are_stored_together_or_not_at_all(site, box, monkeypatch):
    box.want("invoice")
    with monkeypatch.context() as m:
        m.setattr("app.services.billing._billing_record", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            _post(site, _event())
    with box.session(box.owner) as s:
        assert s.scalars(select(StripeEvent)).all() == []
    assert box.rows() == []
    assert _post(site, _event()).json() == {"result": "applied"} and len(box.rows()) == 1


@pytest.mark.parametrize(
    "change", [{"customer": "cus_2"}, {"org": OTHER_ORG}, {"org": None}, {"invoice": None}], ids=str
)
def test_an_invoice_that_is_not_this_orgs_plan_is_ignored(site, box, change):
    box.want("invoice"), box.want("invoice", user=BEN, org=OTHER_ORG)
    assert _post(site, _event(**change)).json() == {"result": "ignored"}
    assert box.rows() == [] and box.rows(OTHER_ORG) == []


def test_a_forged_invoice_event_is_refused(site, box):
    box.want("invoice")
    assert _post(site, _event(), secret="whsec_other").status_code == 400 and box.rows() == []


def test_without_email_set_up_nothing_is_queued_or_stored(site, box):
    box.want("invoice")
    client = client_for(box.app, Keys(), **STRIPE, APP_BASE_URL=BASE)
    client.app.dependency_overrides[get_payments] = lambda: object()
    assert _post(client, _event()).json() == {"result": "ignored"}
    assert box.rows() == [] and box.audit("billing.") == []


def test_other_events_have_no_invoice():
    payload = json.dumps(
        {
            "id": "e",
            "type": "customer.subscription.updated",
            "livemode": False,
            "data": {"object": {"id": "s"}},
        }
    )
    header = stripe.WebhookSignature.generate_signature_header(payload, STRIPE_SECRET)
    event = verify_event(payload.encode(), header, STRIPE_SECRET)
    assert (event.subscription_id, event.invoice_id, event.payment_attempt) == ("s", None, 0)


# --- Resend's HTTP API ----------------------------------------------------------------------------


def _client(url, **kw) -> ResendClient:
    return ResendClient(NoticeSettings(KEY, SENDER, 8, BASE), url=url, **kw)


def _deliver(client) -> NoticeResult:
    return client.deliver(uuid.UUID(int=7), ADDRESS[ANA], EVERY_EMAIL[0])


def _answer(monkeypatch, handler, status, body=b"", headers=()):
    def do_POST(self):
        self.requests.append(
            (self.path, dict(self.headers), self.rfile.read(int(self.headers["Content-Length"])))
        )
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    handler.requests = []
    monkeypatch.setattr(handler, "do_POST", do_POST)


def test_the_request_is_the_documented_one(loopback, monkeypatch):  # noqa: F811
    handler, url = loopback
    _answer(monkeypatch, handler, 200, b'{"id": "made-up"}', [("x-resend-daily-quota", "41")])
    assert _deliver(_client(url)) == NoticeResult(http_status=200, used_today=41)
    [(_, headers, body)] = handler.requests
    headers = {k.lower(): v for k, v in headers.items()}
    assert headers["authorization"] == f"Bearer {KEY}"
    assert headers["idempotency-key"] == f"notice/{uuid.UUID(int=7)}" and headers["user-agent"]
    email = EVERY_EMAIL[0]
    assert json.loads(body) == {
        **{"from": SENDER, "to": [ADDRESS[ANA]], "subject": email.subject},
        **{"text": email.text, "html": email.html},
    }


@pytest.mark.parametrize(
    ("status", "name", "error"),
    [
        (429, "daily_quota_exceeded", NoticeError.QUOTA),
        (429, "monthly_quota_exceeded", NoticeError.QUOTA),
        (429, "rate_limit_exceeded", None),
        (409, "invalid_idempotent_request", NoticeError.SENT_BEFORE),
        (409, "concurrent_idempotent_requests", None),
        (403, "daily_quota_exceeded", None),
        (422, "x", None),
        (500, "application_error", None),
    ],
)
def test_errors_are_told_apart_by_status_and_name(loopback, monkeypatch, status, name, error):  # noqa: F811
    handler, url = loopback
    _answer(monkeypatch, handler, status, json.dumps({"name": name, "message": "secret"}).encode())
    result = _deliver(_client(url))
    assert (result.http_status, result.error, result.accepted) == (status, error, False)


@pytest.mark.parametrize("body", [b"", b"[]", b'{"name": 5}', b"<html>", b'{"name": "' + b"x" * 9000])
def test_an_answer_that_is_not_as_documented_is_just_its_status(loopback, monkeypatch, body):  # noqa: F811
    handler, url = loopback
    _answer(monkeypatch, handler, 429, body, [("retry-after", "99999"), ("x-resend-daily-quota", "many")])
    assert _deliver(_client(url)) == NoticeResult(http_status=429, retry_after_s=3600)


def test_a_redirect_is_not_followed(loopback, monkeypatch):  # noqa: F811
    handler, url = loopback
    _answer(monkeypatch, handler, 307, headers=[("Location", url + "/elsewhere")])
    assert _deliver(_client(url)) == NoticeResult(http_status=307) and len(handler.requests) == 1


def test_the_time_limit_is_for_the_whole_attempt(loopback, monkeypatch):  # noqa: F811
    handler, url = loopback
    monkeypatch.setattr(handler, "drip", True)
    started = time.monotonic()
    assert _deliver(_client(url, timeout_s=1.0)) == NoticeResult(error=NoticeError.TIMEOUT)
    assert time.monotonic() - started < 4


def test_nobody_listening_and_any_other_error(loopback):  # noqa: F811
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    assert _deliver(_client(f"http://127.0.0.1:{free}/")).error is NoticeError.CONNECT_FAILED

    def transport():
        raise OSError(KEY)

    assert _deliver(_client("http://127.0.0.1/", transport=transport)).error is NoticeError.UNEXPECTED


def test_no_address_key_link_or_answer_in_logs_audit_or_output(loopback, box, monkeypatch, caplog):  # noqa: F811
    handler, url = loopback
    box.want("invoice"), box.want("digest"), box.task(), box.invoice()
    with caplog.at_level(logging.DEBUG):
        for status in (403, 200):
            _answer(monkeypatch, handler, status, json.dumps({"message": f"no {ADDRESS[ANA]} here"}).encode())
            box.run(box.worker(_client(url)))
            box.now += RETRY_AFTER[0]
    assert {r.state for r in box.rows()} == {"sent"}
    audit = str([(a.actor, a.entity, a.payload) for a in box.audit("")])
    written = audit + "\n".join(box.lines) + caplog.text
    assert "attempt=1 will_retry (403)" in written
    for value in ("@", "re_made", "https://", "inbox.example", " here", "Maria", "digest:2026", "in_1"):
        assert value not in written


def test_the_audit_page_shows_codes_only(box):
    box.want("invoice"), box.invoice("in_1"), box.invoice("in_2")
    box.resend.answers = [FAILURES["timeout"]]
    box.run()
    box.want("invoice", on=False)
    box.now += RETRY_AFTER[0]
    box.run()
    shown = [details(a.action, a.payload) for a in box.audit()]
    assert {"kind": "invoice", "on": True, "address_changed": False} in shown
    assert {"type": "invoice_paid", "attempt": 1, "outcome": "will_retry", "error_code": "timeout"} in shown
    assert {"type": "invoice_paid", "attempt": 1, "outcome": "sent", "http_status": 200} in shown
    assert {"type": "invoice_paid", "attempts": 1, "cancel_reason": "turned_off"} in shown


# --- the worker command ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({}, "needs RESEND_API_KEY"),
        ({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40}, "refused with DEMO_MODE=true"),
    ],
)
def test_the_worker_refuses_to_start_if_it_could_not_send(monkeypatch, env, said):
    for name, value in {**env, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=said):
        worker_cli.main(["--org", ORG, "--send-notices"])


@pytest.mark.parametrize("flag", [True, False])
def test_the_flag_turns_it_on_and_it_is_off_by_default(monkeypatch, capsys, flag):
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
    worker_cli.main(["--org", ORG, *(["--send-notices"] if flag else [])])
    out = capsys.readouterr().out
    assert (made["notify"] is not None) is flag and f"send_notices={'on' if flag else 'off'}" in out
    assert "re_" not in out and "@" not in out


# --- the API --------------------------------------------------------------------------------------


def _as(user, **claims):
    return bearer(user, **{"email": ADDRESS[user], **claims})


def _put(client, user, kind, on=True, **claims):
    return client.put(f"/notices/{kind}", json={"on": on}, headers=_as(user, **claims))


def test_a_member_sees_and_changes_only_their_own(site, box):
    start = site.get("/notices", headers=_as(ANA)).json()
    assert start == {
        **{"configured": True, "invoice": False, "digest": False, "may_have_invoice": True},
        **{"address": None, "sign_in_address": ADDRESS[ANA], "digest_hour": 10},
    }
    on = _put(site, ANA, "invoice").json()
    assert (on["invoice"], on["address"]) == (True, ADDRESS[ANA])
    for other in (CAROL, BEN):
        seen = site.get("/notices", headers=_as(other))
        assert ADDRESS[ANA] not in seen.text and seen.json()["invoice"] is False
    assert _put(site, ANA, "invoice", on=False).json()["address"] is None


def test_a_reviewer_cannot_have_invoice_notices(site):
    refused = _put(site, CAROL, "invoice")
    assert (refused.status_code, refused.json()["detail"]) == (409, "only an owner gets invoice notices")
    assert _put(site, CAROL, "digest").status_code == 200


def test_the_address_is_never_taken_from_the_request(site, box):
    for body in ({"on": True, "email": "x@evil.example"}, {"on": True, "user_id": str(CAROL)}, {"on": "yes"}):
        assert site.put("/notices/digest", json=body, headers=_as(ANA)).status_code == 422
    meta = {"email": None, "user_metadata": {"email": "x@evil.example", "email_verified": True}}
    assert _put(site, ANA, "digest", **meta).status_code == 409  # the user can write user_metadata
    assert _put(site, ANA, "digest", email="a@b.com\nBcc: c@d.com").status_code == 409
    assert _settings(box) == []


def test_who_is_not_a_member_has_no_notices(site, box):
    assert site.get("/notices").status_code == 401
    assert site.put("/notices/digest", json={"on": True}).status_code == 401
    assert _put(site, ANA, "reply").status_code == 422
    box.remove()
    assert _put(site, ANA, "digest").status_code == 403


def test_without_email_set_up_one_can_only_turn_off(site, box):
    _put(site, ANA, "digest")
    client = client_for(box.app, Keys())
    seen = client.get("/notices", headers=_as(ANA)).json()
    assert (seen["configured"], seen["digest"], seen["digest_hour"]) == (False, True, None)
    assert _put(client, ANA, "invoice").status_code == 503
    assert _put(client, ANA, "digest", on=False).json()["digest"] is False


def test_the_orgs_pause_does_not_stop_notices(site, box):
    _put(site, ANA, "digest"), box.task()
    paused = site.post("/automation/pause", json={"expected_version": 0}, headers=bearer(ANA))
    assert paused.json()["paused"] is True
    box.run()
    assert box.resend.to == [ADDRESS[ANA]]


def test_the_outbox_never_names_a_contact(box):
    """An org full of messages and contacts: the only address used is the member's own."""
    with box.session(box.owner, "full") as s:
        fill_org(s, "full")
        s.commit()
    box.want("digest"), box.want("invoice"), box.task(), box.invoice()
    with box.session(box.owner) as s:
        add_draft(s)
    box.run()
    assert set(box.resend.to) == {ADDRESS[ANA]}


# --- Supabase's template --------------------------------------------------------------------------


def test_the_template_for_the_sign_in_link_has_the_link_and_loads_nothing():
    template = (Path(__file__).parents[2] / "docs/email/magic-link.html").read_text()
    assert template.count("{{") == 1 and 'href="{{ .ConfirmationURL }}"' in template
    assert not any(tag in template for tag in ("<img", "src=", "<script", "<style", "http"))
