"""Telling the customer's CRM about approved replies (task 2.13, ADR 0046): rules, outbox, worker and API.

On Postgres the app connects as inbox_app, under row level security. The CRM is the fake, or a HubSpot
stand-in on this machine; nothing outside it is called. Synthetic data only."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.cli import worker as worker_cli
from app.config import Settings
from app.crm import syncer as syncer_module
from app.crm.factory import make_crm
from app.crm.fake import FakeCRMProvider
from app.crm.hubspot import HubSpotProvider, _name_fields, _retry_after
from app.crm.syncer import LOOK_EVERY_S, Syncer
from app.db.models import AuditLog, CrmSync, DraftRecord, Message, OrgAutomation, Task
from app.db.org import bind_org
from app.domain.audit_view import details
from app.domain.crm import (
    LEASE,
    MAX_ATTEMPTS,
    RETRY_AFTER,
    WORK_FOR_S,
    CrmContact,
    CrmError,
    CrmProblem,
    CrmTask,
    Interaction,
    address_problem,
    checked_id,
    may_sync,
    retry_at,
)
from app.domain.drafts import DraftStatus
from app.main import create_app
from app.services import crm_sync as service
from app.services import review
from app.services.review import Conflict, NotFound
from tests.factories import CLEAN_BODY, NOW, ORG, OTHER_ORG, REVIEWER, SENDER, add_contact, add_draft
from tests.hubspot_stand_in import SAID, TOKEN, HubSpotStandIn
from tests.pg import needs_postgres
from tests.signin import ANA, BEN, Keys, bearer, client_for
from tests.test_automation import CAROL, world  # noqa: F401
from tests.test_extraction_push import only_this_machine
from tests.test_worker import Run, _seed, _statuses

ENV = {"CRM_PROVIDER": "hubspot", "CRM_TOKEN": TOKEN, "CRM_ORG_ID": ORG}
NAME = "Maria Lopez"
TITLE = "Call about the late order"
DOWN = CrmError(http_status=500)


class Box:
    def __init__(self, app, owner) -> None:
        self.app, self.owner = app, owner
        self.now, self.clock = NOW, 1000.0
        self.lines: list[str] = []
        self.crm = FakeCRMProvider()

    def session(self, factory=None, org=ORG):
        s = (factory or self.app)()
        bind_org(s, org)
        return s

    def add(self, org=ORG, *, name=NAME, source="email", tasks=(), **kw) -> DraftRecord:
        with self.session(self.owner, org) as s:
            draft = add_draft(s, org_id=org, **kw)
            add_contact(s, org_id=org, email=kw.get("sender", SENDER)).name = name
            s.get(Message, draft.message_id).source = source
            for i, (title, status) in enumerate(tasks):
                at = NOW + timedelta(seconds=i)
                s.add(
                    Task(
                        **{"org_id": org, "message_id": draft.message_id, "kind": "todo", "title": title},
                        **{"status": status, "urgency": "high", "created_by": REVIEWER, "created_at": at},
                    )
                )
            s.commit()
            s.refresh(draft)
            return draft

    def act(self, action, draft, *, version=1, sync=True, org=ORG, **kw):
        if action != "reject":
            kw = {"acknowledged_flags": [], "sync_crm": sync, **kw}
        with self.session(org=org) as s:
            return getattr(review, action)(
                s,
                **{"org_id": org, "draft_id": draft.id, "reviewer": REVIEWER},
                **{"expected_version": version, "now": self.now},
                **kw,
            )

    def queued(self, org=ORG, **kw) -> DraftRecord:
        draft = self.add(org, **kw)
        self.act("approve", draft, org=org)
        return draft

    def syncer(self, crm=None, org=ORG) -> Syncer:
        return Syncer(
            self.app,
            crm or self.crm,
            org_id=org,
            link_base="https://inbox.example/",
            now=lambda: self.now,
            clock=lambda: self.clock,
            log=self.lines.append,
        )

    def rows(self, org=ORG) -> list[CrmSync]:
        with self.session(self.owner, org) as s:
            return list(s.scalars(select(CrmSync).where(CrmSync.org_id == org).order_by(CrmSync.created_at)))

    def row(self, org=ORG) -> CrmSync:
        [row] = self.rows(org)
        return row

    def audit(self, prefix="crm.", org=ORG) -> list[AuditLog]:
        with self.session(self.owner, org) as s:
            query = select(AuditLog).where(AuditLog.org_id == org, AuditLog.action.startswith(prefix))
            return list(s.scalars(query.order_by(AuditLog.created_at)))

    def outcomes(self) -> list[tuple]:
        return [(a.payload["attempt"], a.payload["outcome"]) for a in self.audit("crm.attempt")]

    def to_next_attempt(self):
        self.now = service.utc(self.row().next_attempt_at)
        self.clock += 100_000


@pytest.fixture
def box(app_db):
    return Box(*app_db)


# --- the rules ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "problem"),
    [
        ("maria.lopez@example.com", None),
        ("Info@example.com", None),  # people read it
        ("support+42@example.com", None),
        ("noreply@example.com", "automated_address"),
        ("No-Reply@example.com", "automated_address"),
        ("no_reply+x1@example.com", "automated_address"),
        ("calendar-noreply@example.com", "automated_address"),
        ("donotreply@example.com", "automated_address"),
        ("MAILER-DAEMON@example.com", "automated_address"),
        ("postmaster@example.com", "automated_address"),
        ("bounces+123=x@example.com", "automated_address"),
        ("Maria Lopez", "no_address"),
        ("", "no_address"),
        ("a@example.com, b@example.com", "no_address"),
        ("a" * 250 + "@example.com", "no_address"),
    ],
)
def test_which_addresses_are_no_person(address, problem):
    assert address_problem(address) == problem


def test_only_an_approved_draft_may_sync_also_during_and_after_a_send():
    assert {s for s in DraftStatus if not may_sync(s)} == {"pending", "rejected"}


def test_the_pauses_grow_last_about_a_day_and_respect_what_the_crm_asks():
    assert list(RETRY_AFTER) == sorted(set(RETRY_AFTER))
    assert timedelta(hours=22) < sum(RETRY_AFTER, timedelta()) < timedelta(hours=26)
    assert retry_at(1, NOW, timedelta(seconds=5)) == NOW + RETRY_AFTER[0]  # never sooner
    assert retry_at(1, NOW, timedelta(hours=3)) == NOW + timedelta(hours=3)
    assert retry_at(1, NOW, timedelta(days=900)) == NOW + timedelta(hours=24)
    assert retry_at(MAX_ATTEMPTS, NOW, timedelta(hours=3)) is None


def test_a_name_becomes_hubspots_two_fields():
    assert _name_fields("Maria Lopez") == {"firstname": "Maria", "lastname": "Lopez"}
    assert _name_fields(" Ana  Maria Lopez ") == {"firstname": "Ana Maria", "lastname": "Lopez"}
    assert _name_fields("Maria") == {"firstname": "Maria"}
    assert _name_fields(None) == _name_fields("  ") == {}


def test_retry_after_is_seconds_or_a_date():
    assert _retry_after("7") == timedelta(seconds=7)
    assert _retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == timedelta()
    assert _retry_after("Fri, 21 Oct 2089 07:28:00 GMT") > timedelta(days=1000)
    for other in (None, "", "-5", "soon", "9" * 30, "1.5"):
        assert _retry_after(other) is None


@pytest.mark.parametrize("value", [None, "", "../x", "1/2", 1.5, True, "9" * 65, {"a": 1}])
def test_an_id_that_cannot_be_one_is_refused(value):
    with pytest.raises(CrmError) as caught:
        checked_id(value)
    assert caught.value.problem == "bad_answer"
    assert checked_id(123) == checked_id("123") == "123"


# --- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        *({k: v for k, v in ENV.items() if k != left_out} for left_out in ENV),
        {**ENV, "CRM_PROVIDER": "salesforce"},
        {**ENV, "CRM_TOKEN": "short-made-up"},
        {**ENV, "CRM_TOKEN": "made up token with spaces in it"},
        {**ENV, "CRM_TOKEN": "made-up-token-för-tests-only"},
        {**ENV, "CRM_ORG_ID": "Not An Org"},
        {**ENV, "CRM_PROVIDER": "fake", "APP_ENV": "production"},
    ],
)
def test_half_or_wrongly_set_up_is_a_start_error_that_never_shows_the_token(env):
    with pytest.raises(ValueError, match="CRM settings are incomplete|CRM_") as caught:
        Settings.from_env(env)
    assert env.get("CRM_TOKEN", TOKEN) not in str(caught.value)


def test_settings_do_not_show_the_token():
    settings = Settings.from_env(ENV)
    crm = make_crm(settings.crm)
    assert isinstance(crm, HubSpotProvider)
    assert isinstance(make_crm(Settings.from_env({**ENV, "CRM_PROVIDER": "fake"}).crm), FakeCRMProvider)
    assert TOKEN not in repr(settings) + repr(settings.crm) + repr(crm) + str(crm)
    assert settings.syncs_crm(ORG) and not settings.syncs_crm(OTHER_ORG)
    assert not Settings.from_env({}).syncs_crm(ORG)


def test_what_is_sent_is_not_shown_by_repr():
    contact = CrmContact(email=SENDER, name=NAME)
    assert SENDER not in repr(contact) and NAME not in repr(contact)
    assert TITLE not in repr(CrmTask(reference="r", at=NOW, title=TITLE, urgency="low"))


def test_the_public_demo_syncs_nothing_and_has_no_route():
    demo = Settings.from_env({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40})
    assert demo.crm is None and not demo.syncs_crm(ORG)
    assert not any("crm" in path for path in create_app(demo).openapi()["paths"])
    assert any("crm" in path for path in create_app(Settings.from_env(ENV)).openapi()["paths"])


# --- the outbox -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "extra", "queued"),
    [
        ("approve", {}, 1),
        ("edit_and_approve", {"body": "Thanks, noted."}, 1),
        ("reject", {"reason": "no"}, 0),
    ],
)
def test_each_decision_queues_one_row_or_none(box, action, extra, queued):
    draft = box.add()
    assert box.rows() == []  # a draft that waits for review is not told
    assert box.act(action, draft, **extra).changed
    assert not box.act(action, draft, **extra).changed  # pressed twice
    assert [(r.draft_id, r.state, r.attempts, r.steps) for r in box.rows()] == [
        (draft.id, "pending", 0, {})
    ] * queued
    [decided] = [a for a in box.audit("draft.") if a.action != "draft.flags_acknowledged"]
    assert details(decided.action, decided.payload).get("crm_queued") == (True if queued else None)


def test_nothing_is_queued_without_a_crm_and_nothing_older_is_synced_later(box):
    box.act("approve", box.add(), sync=False)
    assert box.rows() == [] and box.syncer().tick() == LOOK_EVERY_S
    assert box.crm.contacts == {}


@pytest.mark.parametrize("fails", ["record", "queue_sync"])
def test_a_rollback_leaves_no_row_and_no_approval(box, monkeypatch, fails):
    def broken(*args, **kwargs):
        raise RuntimeError("lost")

    draft = box.add()
    monkeypatch.setattr(review, fails, broken)
    with pytest.raises(RuntimeError):
        box.act("approve", draft)
    assert box.rows() == []
    with box.session(box.owner) as s:
        assert s.get(DraftRecord, draft.id).status == "pending"


def test_the_row_has_no_place_for_customer_data(box):
    assert {c.name for c in CrmSync.__table__.columns} == {
        *("id", "org_id", "draft_id", "state", "steps", "attempts", "next_attempt_at", "claimed_at"),
        *("last_attempt_at", "http_status", "error_code", "version", "created_at"),
    }
    box.queued(tasks=[(TITLE, "open")])
    box.syncer().tick()
    assert all(value[0] in "cit" and value[1:].isdigit() for value in box.row().steps.values())


# --- syncing --------------------------------------------------------------------------------------


def test_an_approved_draft_gives_a_contact_an_interaction_and_the_open_tasks(box):
    draft = box.queued(tasks=[(TITLE, "open"), ("Old", "done"), ("Second", "open"), ("Off", "cancelled")])
    syncer = box.syncer()
    assert syncer.tick() == 0.0 and syncer.tick() == LOOK_EVERY_S
    row = box.row()
    assert (row.state, row.attempts, row.claimed_at, row.http_status) == ("synced", 1, None, None)
    [(contact_id, contact)] = box.crm.contacts.items()
    assert contact == {"email": SENDER, "name": NAME}
    [(to, interaction)] = box.crm.interactions.values()
    assert to == contact_id and interaction == Interaction(
        reference=row.id.hex,
        at=NOW,
        channel="email",
        category="other",
        urgency="normal",
        link=f"https://inbox.example/drafts/{draft.id}",
    )
    assert [(to, t.title, t.urgency) for to, t in box.crm.tasks.values()] == [
        (contact_id, TITLE, "high"),
        (contact_id, "Second", "high"),
    ]
    [attempt] = box.audit()
    assert details(attempt.action, attempt.payload) == {"attempt": 1, "outcome": "synced", "steps_done": 4}


def test_a_form_message_is_synced_as_one_whose_address_nobody_checked(box):
    box.queued(source="form", name=None)
    box.syncer().tick()
    [(_, interaction)] = box.crm.interactions.values()
    assert interaction.channel == "form" and box.row().state == "synced"


@pytest.mark.parametrize(
    ("sender", "reason"), [("noreply@example.com", "automated_address"), ("Somebody", "no_address")]
)
def test_an_address_that_is_no_person_is_skipped(box, sender, reason):
    box.queued(sender=sender)
    assert box.syncer().tick() == 0.0
    row = box.row()
    assert (row.state, row.attempts, row.error_code) == ("skipped", 0, reason)
    assert box.crm.contacts == {}
    [audit] = box.audit()
    assert audit.action == "crm.skipped"
    assert details(audit.action, audit.payload) == {"attempts": 0, "error_code": reason}


def test_a_draft_that_is_not_approved_is_never_synced(box):
    """Nothing in the program takes an approval back; this is the last check before the call."""
    draft = box.queued()
    with box.session(box.owner) as s:
        s.get(DraftRecord, draft.id).status = "rejected"
        s.commit()
    box.syncer().tick()
    assert (box.row().state, box.row().error_code, box.crm.contacts) == ("skipped", "not_approved", {})


def test_neither_a_pause_nor_an_opt_out_stops_it(box):
    draft = box.queued()
    with box.session(box.owner) as s:
        s.add(OrgAutomation(org_id=ORG, paused=True, changed_by=REVIEWER, changed_at=NOW, version=1))
        add_contact(s, opted_out=True)
    box.syncer().tick()
    assert box.row().state == "synced"
    with box.session(box.owner) as s:
        kept = s.get(DraftRecord, draft.id)
        assert (kept.status, kept.send_attempts, kept.send_request_id) == ("approved", 0, None)


def test_no_transaction_is_open_during_a_call(box):
    box.queued()
    seen = []

    class Watching(FakeCRMProvider):
        def log_interaction(self, *args, **kw):
            seen.append((box.row().state, box.row().steps))  # claimed and marked, both committed
            box.act("approve", box.add())  # and nothing waits for a lock
            return super().log_interaction(*args, **kw)

    syncer = box.syncer(Watching())
    syncer.tick()
    assert seen == [("syncing", {"contact": "c1", "interaction": None})]


FAILURES = {
    "redirect": CrmError(http_status=302),
    "401": CrmError(http_status=401),
    "403": CrmError(http_status=403),
    "404": CrmError(http_status=404),
    "409": CrmError(http_status=409),
    "429": CrmError(http_status=429, retry_after=timedelta(seconds=3)),
    "5xx": CrmError(http_status=503),
    "timeout": CrmError(problem=CrmProblem.TIMEOUT),
}


@pytest.mark.parametrize("name", FAILURES)
def test_every_failure_is_retried_with_growing_pauses_until_failed(box, name):
    box.queued()
    wanted = FAILURES[name]
    box.crm.fail = [wanted] * 20
    syncer, made = box.syncer(), []
    while box.row().state != "failed":
        made.append(box.now)
        assert syncer.tick() == (3.0 if name == "429" else 0.0)
        assert syncer.tick() == (3.0 if name == "429" else LOOK_EVERY_S)  # not before it is due
        if box.row().state == "pending":
            box.to_next_attempt()
    assert [b - a for a, b in zip(made, made[1:], strict=False)] == list(RETRY_AFTER)
    assert box.outcomes() == [
        *((n, "will_retry") for n in range(1, MAX_ATTEMPTS)),
        (MAX_ATTEMPTS, "failed"),
    ]
    ended = box.audit()[-1]
    assert ended.action == "crm.failed"
    assert details(ended.action, ended.payload) == {"attempts": MAX_ATTEMPTS, "steps_done": 0}
    shown = details("crm.attempt", box.audit("crm.attempt")[0].payload)
    assert (shown.get("http_status"), shown.get("error_code")) == (wanted.http_status, wanted.problem)
    box.to_next_attempt()
    box.now += timedelta(days=30)
    assert syncer.tick() == LOOK_EVERY_S  # the end


def test_a_limit_pauses_all_syncs_as_long_as_the_crm_asks(box):
    box.queued(), box.queued()
    box.crm.fail = [CrmError(http_status=429, retry_after=timedelta(seconds=90))]
    syncer = box.syncer()
    assert syncer.tick() == 90.0
    box.clock += 89
    assert syncer.tick() == 1.0 and box.crm.contacts == {}
    box.clock += 1
    assert syncer.tick() == 0.0 and sorted(r.state for r in box.rows()) == ["pending", "synced"]


def test_a_failing_sync_does_not_hold_up_the_others(box):
    box.queued(), box.queued()
    box.crm.fail = [DOWN]
    syncer = box.syncer()
    assert [syncer.tick(), syncer.tick()] == [0.0, 0.0]
    assert sorted(r.state for r in box.rows()) == ["pending", "synced"]


def test_a_failing_crm_stops_neither_approvals_triage_replies_nor_the_webhook(box):
    _seed(box.owner, 1, 2)
    box.crm.fail = [CrmError(problem=CrmProblem.TIMEOUT)] * 9
    box.queued(), box.queued()  # approved while it is down
    replies, pushes = [], []
    run = Run(
        box.app,
        crm=box.syncer().tick,
        dispatch=lambda: replies.append(1) or LOOK_EVERY_S,
        push=lambda: pushes.append(1) or LOOK_EVERY_S,
    )
    run.steps(2)
    assert list(_statuses(box.owner).values()).count("drafted") >= 2
    assert len(replies) == len(pushes) == 2 and len(box.outcomes()) == 2


def test_a_broken_database_pauses_this_step_only(box, monkeypatch):
    def broken(*args):
        raise ConnectionError(TOKEN)

    _seed(box.owner, 1)
    monkeypatch.setattr(syncer_module, "claim_next", broken)
    Run(box.app, crm=box.syncer().tick).step()
    assert "drafted" in _statuses(box.owner).values()
    assert box.lines == ["CRM sync paused error=ConnectionError; retrying"]


def test_a_slow_crm_gives_the_others_their_turn_and_goes_on_where_it_was(box):
    box.queued(tasks=[("One", "open"), ("Two", "open")])

    class Slow(FakeCRMProvider):
        def _new(self, kind):
            box.clock += WORK_FOR_S / 2 + 1
            return super()._new(kind)

    crm = Slow()
    syncer = box.syncer(crm)
    assert syncer.tick() == 0.0
    assert (box.row().state, box.row().attempts) == ("pending", 0)
    while syncer.tick() == 0.0:
        pass
    assert box.row().state == "synced" and len(crm.contacts) == len(crm.interactions) == 1
    assert [t.title for _, t in crm.tasks.values()] == ["One", "Two"]
    assert box.outcomes() == [(1, "continued"), (1, "synced")]


# --- nothing twice --------------------------------------------------------------------------------


class Killed(BaseException):
    pass


@pytest.mark.parametrize("when", ["before the call", "after the call", "after it is stored"])
@pytest.mark.parametrize("step", ["contact", "interaction", "task"])
def test_a_crash_at_any_step_doubles_nothing(box, step, when):
    box.queued(tasks=[("One", "open"), ("Two", "open")])
    crm, method = box.crm, {"contact": "upsert_contact", "interaction": "log_interaction"}
    name = method.get(step, "create_task")
    real = getattr(crm, name)

    def dies(*args, **kw):
        if when == "after the call":
            real(*args, **kw)
        raise Killed

    syncer = box.syncer()
    if when == "after it is stored":
        save = syncer._save

        def save_and_die(claim, saved, external_id):
            save(claim, saved, external_id)
            if saved.startswith(step) and external_id is not None:
                raise Killed

        syncer._save = save_and_die
    else:
        setattr(crm, name, dies)
    with pytest.raises(Killed):
        syncer.tick()
    assert box.row().state == "syncing"
    crm.__dict__.pop(name, None)

    box.now += LEASE - timedelta(seconds=1)
    assert box.syncer().tick() == LOOK_EVERY_S
    box.now += timedelta(seconds=1)
    assert box.syncer().tick() == 0.0
    assert len(crm.contacts) == len(crm.interactions) == 1 and len(crm.tasks) == 2
    assert box.outcomes() == [(1, "unknown"), (2, "synced")]
    assert box.audit()[0].payload["error_code"] == "worker_stopped"


@pytest.mark.parametrize("at", [0, 1, 2, 3])
def test_a_lost_answer_at_any_call_doubles_nothing(box, at):
    """The CRM did it, and we never heard."""
    box.queued(tasks=[("One", "open"), ("Two", "open")])
    calls, real = [], FakeCRMProvider._fail

    class Lossy(FakeCRMProvider):
        def _fail(self, *, lost):
            if lost:
                calls.append(1)
                if len(calls) == at + 1:
                    raise CrmError(problem=CrmProblem.TIMEOUT)
            real(self, lost=lost)

    crm = Lossy()
    syncer = box.syncer(crm)
    syncer.tick()
    assert box.row().state == "pending"
    box.to_next_attempt()
    syncer.tick()
    assert box.row().state == "synced"
    assert (len(crm.contacts), len(crm.interactions), len(crm.tasks)) == (1, 1, 2)


def test_a_worker_that_comes_back_after_its_lease_changes_nothing(box):
    box.queued()

    class Slow(FakeCRMProvider):
        def upsert_contact(self, contact):
            box.now += LEASE
            box.syncer().tick()  # another worker takes over, and finishes
            return super().upsert_contact(contact)

    box.syncer(Slow()).tick()
    assert box.row().state == "synced" and box.outcomes() == [(1, "unknown"), (2, "synced")]
    assert "the claim had run out" in box.lines[-1]


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_at_once_sync_each_draft_once(box):
    wanted = {box.queued(sender=f"person{i}@example.com").id for i in range(12)}
    start = threading.Barrier(2, timeout=20)
    crms, errors = [FakeCRMProvider(), FakeCRMProvider()], []

    def work(crm):
        try:
            syncer = box.syncer(crm)
            start.wait()
            while syncer.tick() == 0.0:
                pass
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(c,)) for c in crms]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    told = [i.link.rsplit("/", 1)[1] for c in crms for _, i in c.interactions.values()]
    assert errors == [] and sorted(told) == sorted(map(str, wanted))
    assert {(r.state, r.attempts) for r in box.rows()} == {("synced", 1)}


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_that_chose_the_same_row_make_one_claim(box, monkeypatch):
    box.queued()
    both_read, real = threading.Barrier(2, timeout=20), service._write
    waited, claims = threading.local(), []

    def write(*args, **kwargs):
        if not getattr(waited, "done", False):
            waited.done = True
            both_read.wait()
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "_write", write)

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
    box.queued(OTHER_ORG)
    assert box.syncer().tick() == LOOK_EVERY_S
    assert box.crm.contacts == {} and box.row(OTHER_ORG).state == "pending"


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_the_database_hides_another_orgs_syncs_from_inbox_app(box):
    """Without any org in the query, as inbox_app."""
    box.queued()
    box.queued(OTHER_ORG)
    with box.session() as s:
        assert [r.org_id for r in s.scalars(select(CrmSync))] == [ORG]
        assert s.query(CrmSync).update({"attempts": 9}) == 1
        s.rollback()


# --- HubSpot, as a stand-in on this machine -------------------------------------------------------


@pytest.fixture
def hubspot(monkeypatch):
    only_this_machine(monkeypatch)
    stand_in = HubSpotStandIn()
    yield stand_in
    stand_in.close()


def _provider(hubspot, token=TOKEN, **kw) -> HubSpotProvider:
    return HubSpotProvider(token, base_url=hubspot.url, **kw)


def _interaction(reference="a" * 32, **kw) -> Interaction:
    values = {"at": NOW, "channel": "email", "category": "quote", "urgency": "high", "link": None, **kw}
    return Interaction(reference=reference, **values)


def test_a_new_contact_has_the_address_and_the_name_and_no_other_field(hubspot):
    crm = _provider(hubspot)
    made = crm.upsert_contact(CrmContact(email=SENDER, name=NAME))
    assert hubspot.calls == [("POST", "contacts/batch/read"), ("POST", "contacts")]
    path, headers, body = hubspot.requests[-1]
    assert json.loads(body) == {"properties": {"email": SENDER, "firstname": "Maria", "lastname": "Lopez"}}
    assert headers["authorization"] == f"Bearer {TOKEN}" and headers["content-type"] == "application/json"
    assert made in hubspot.objects["contacts"]
    assert crm.upsert_contact(CrmContact(email=SENDER, name=NAME)) == made  # found, and left alone
    assert hubspot.calls[2:] == [("POST", "contacts/batch/read")]


@pytest.mark.parametrize(
    ("there", "after"),
    [
        ({}, {"firstname": "Maria", "lastname": "Lopez"}),
        ({"firstname": "", "lastname": None}, {"firstname": "Maria", "lastname": "Lopez"}),
        ({"firstname": "Marie"}, {"firstname": "Marie"}),
        ({"lastname": "Lopez-Diaz"}, {"lastname": "Lopez-Diaz"}),
        ({"firstname": "Marie", "lastname": "L."}, {"firstname": "Marie", "lastname": "L."}),
    ],
)
def test_an_existing_contact_is_filled_only_where_it_has_no_name(hubspot, there, after):
    kept = {"lifecyclestage": "customer", "hs_marketable_status": "false", "hs_email_optout": "true"}
    known = hubspot.add_contact(SENDER, **there, **kept)
    assert _provider(hubspot).upsert_contact(CrmContact(email=SENDER, name=NAME)) == known
    assert hubspot.objects["contacts"][known]["properties"] == {
        "email": SENDER,
        **kept,
        **after,
        "note": SAID,
    }
    written = [
        json.loads(body)
        for (method, _), (_, _, body) in zip(hubspot.calls, hubspot.requests, strict=True)
        if method == "PATCH"
    ]
    assert all(set(w["properties"]) <= {"firstname", "lastname"} for w in written)


def test_a_contact_that_someone_else_makes_in_between_is_used(hubspot):
    known = hubspot.add_contact(SENDER, firstname="Marie")
    hubspot.instead[("POST", "contacts/batch/read")] = [404]  # not there yet when we look
    assert _provider(hubspot).upsert_contact(CrmContact(email=SENDER, name=NAME)) == known
    assert [path for _, path in hubspot.calls] == ["contacts/batch/read", "contacts", "contacts/batch/read"]


def test_a_conflict_that_explains_nothing_is_a_failure(hubspot):
    hubspot.instead[("POST", "contacts")] = [409]
    with pytest.raises(CrmError) as caught:
        _provider(hubspot).upsert_contact(CrmContact(email=SENDER, name=None))
    assert caught.value.http_status == 409


def test_the_interaction_and_the_task_hold_exactly_what_is_promised(hubspot):
    crm = _provider(hubspot)
    crm.log_interaction("42", _interaction(link="https://inbox.example/drafts/1?a=1&b=2"), look_first=False)
    crm.create_task(
        "42", CrmTask(reference="b" * 32, at=NOW, title="A <b>", urgency="urgent"), look_first=False
    )
    note, task = (json.loads(body) for _, _, body in hubspot.requests)
    link = {"associationCategory": "HUBSPOT_DEFINED"}
    assert note == {
        "properties": {
            "hs_timestamp": "2026-12-09T10:00:00Z",
            "hs_note_body": "Reply approved in AI Inbox<br>Channel: Email<br>Category: quote<br>Urgency: high"
            '<br><a href="https://inbox.example/drafts/1?a=1&amp;b=2">Open the reply</a>'
            f"<br>Reference: {'a' * 32}",
        },
        "associations": [{"to": {"id": "42"}, "types": [{**link, "associationTypeId": 202}]}],
    }
    assert task == {
        "properties": {
            "hs_timestamp": "2026-12-09T10:00:00Z",
            "hs_task_subject": "A <b>",
            "hs_task_body": f"Urgency: urgent<br>Reference: {'b' * 32}",
            "hs_task_status": "NOT_STARTED",
            "hs_task_priority": "HIGH",
            "hs_task_type": "TODO",
        },
        "associations": [{"to": {"id": "42"}, "types": [{**link, "associationTypeId": 204}]}],
    }
    assert "sent" not in note["properties"]["hs_note_body"].lower()


def test_looking_first_finds_only_our_own_earlier_one(hubspot):
    crm = _provider(hubspot)
    first = crm.log_interaction("42", _interaction(), look_first=True)
    assert hubspot.calls == [("POST", "notes/search"), ("POST", "notes")]
    assert crm.log_interaction("42", _interaction(), look_first=True) == first
    assert crm.log_interaction("42", _interaction("c" * 32), look_first=True) != first
    assert len(hubspot.objects["notes"]) == 2
    hubspot.hidden_from_search.add(first)  # the limit that the ADR names: the search lags behind
    assert crm.log_interaction("42", _interaction(), look_first=True) != first


@pytest.mark.parametrize("status", [301, 302, 307, 400, 401, 403, 404, 409, 423, 429, 477, 500, 502, 503])
def test_anything_but_2xx_is_an_error_without_words_and_a_redirect_is_not_followed(hubspot, status):
    hubspot.instead[("POST", "notes")] = [status]
    hubspot.headers = {"Location": hubspot.url + "/crm/objects/2026-09/notes", "Retry-After": "11"}
    with pytest.raises(CrmError) as caught:
        _provider(hubspot).log_interaction("42", _interaction(), look_first=False)
    assert caught.value.http_status == status and caught.value.retry_after == timedelta(seconds=11)
    assert SAID not in str(caught.value) and caught.value.__cause__ is None
    assert len(hubspot.calls) == 1


def test_a_wrong_token_is_a_401(hubspot):
    with pytest.raises(CrmError) as caught:
        _provider(hubspot, "another-made-up-token").upsert_contact(CrmContact(email=SENDER, name=None))
    assert caught.value.http_status == 401 and "another" not in str(caught.value)


@pytest.mark.parametrize("answer", [b"", b"not json", b"[]", b'{"id": "../1"}', b"{}", b"x" * 1_000_001])
def test_an_answer_without_an_id_is_a_failure(hubspot, answer):
    hubspot.instead[("POST", "notes")] = [answer]
    with pytest.raises(CrmError) as caught:
        _provider(hubspot).log_interaction("42", _interaction(), look_first=False)
    assert caught.value.problem == "bad_answer"


def test_the_time_limit_is_for_the_whole_call(hubspot):
    hubspot.instead[("POST", "notes")] = ["drip"]
    started = time.monotonic()
    with pytest.raises(CrmError) as caught:
        _provider(hubspot, timeout_s=1.0).log_interaction("42", _interaction(), look_first=False)
    assert caught.value.problem == "timeout" and time.monotonic() - started < 4


def test_an_error_of_the_library_becomes_a_word_from_a_fixed_list():
    for raised, problem in (
        (httpx.ConnectError(TOKEN), "connect_failed"),
        (httpx.ReadError(TOKEN), "network_error"),
        (OSError(TOKEN), "unexpected"),
    ):

        def transport(raised=raised):
            raise raised

        with pytest.raises(CrmError) as caught:
            HubSpotProvider(TOKEN, transport=transport).upsert_contact(CrmContact(email=SENDER, name=None))
        assert caught.value.problem == problem and TOKEN not in str(caught.value)


@pytest.mark.parametrize("call", ["contacts", "notes", "tasks"])
def test_an_answer_lost_by_hubspot_doubles_nothing(hubspot, box, call):
    box.queued(tasks=[(TITLE, "open")])
    hubspot.instead[("POST", call)] = ["lost"]
    syncer = box.syncer(_provider(hubspot))
    syncer.tick()
    assert (box.row().state, box.row().error_code) == ("pending", "network_error")
    box.to_next_attempt()
    syncer.tick()
    assert box.row().state == "synced"
    assert {kind: len(made) for kind, made in hubspot.objects.items()} == {
        **{"contacts": 1, "notes": 1, "tasks": 1}
    }


def test_no_customer_data_token_or_answer_in_logs_audit_or_output(hubspot, box, caplog):
    box.queued(tasks=[(TITLE, "open")])
    box.queued(sender="other.person@example.com")
    hubspot.instead = {("POST", "tasks"): [400, "lost"], ("POST", "contacts/batch/read"): [None, 403]}
    syncer = box.syncer(_provider(hubspot))
    with caplog.at_level(logging.DEBUG):
        for _ in range(4):
            while syncer.tick() == 0.0:
                pass
            box.now += timedelta(hours=3)
    assert {r.state for r in box.rows()} == {"synced"}
    rows = [(a.actor, a.entity, a.payload) for a in box.audit("")]
    written = str(rows) + "\n".join(box.lines) + caplog.text
    assert "will_retry (400)" in written and "(403)" in written
    external = [i for made in hubspot.objects.values() for i in made]
    assert external and not any(i in str([a.payload for a in box.audit()]) for i in external)
    for secret in (
        *(TOKEN, SAID, SENDER, "other.person", "Maria", "Lopez", TITLE, CLEAN_BODY),
        *("Question about my order", "where is my order", "inbox.example"),
    ):
        assert secret not in written
    sent = b"".join(body for _, _, body in hubspot.requests).decode()
    for never in (CLEAN_BODY, "Question about my order", "where is my order", "Orders ship"):
        assert never not in sent
    assert not any("@" in path for path, _, _ in hubspot.requests)


# --- the worker command ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "args", "said"),
    [
        ({}, ["--org", ORG], "needs the CRM_"),
        (ENV, ["--org", OTHER_ORG], "is another org than --org"),
        ({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "d" * 40}, ["--org", ORG], "refused with DEMO_MODE"),
    ],
)
def test_the_worker_refuses_to_start_if_it_could_not_sync(monkeypatch, env, args, said):
    for name, value in {**env, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=said):
        worker_cli.main([*args, "--sync-crm"])


@pytest.mark.parametrize("flag", [True, False])
def test_the_flag_turns_it_on_and_the_first_line_shows_only_the_provider(monkeypatch, capsys, flag):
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
    worker_cli.main(["--org", ORG, *(["--sync-crm"] if flag else [])])
    out = capsys.readouterr().out
    assert (made["crm"] is not None) is flag and made["push"] is None
    assert f"sync_crm={'on crm=hubspot' if flag else 'off'}" in out and TOKEN not in out


# --- the API --------------------------------------------------------------------------------------


@pytest.fixture
def site(world, app_db):  # noqa: F811
    """(client with the CRM set up for acme, box). Ana owns acme, Carol reviews, Ben owns globex."""
    return client_for(app_db[0], Keys(), **ENV), Box(*app_db)


def _get(client, draft, user=ANA):
    return client.get(f"/drafts/{draft.id}", headers=bearer(user)).json()["crm"]


def _again(client, draft, shown, user=ANA, **changes):
    body = {"expected_version": shown["version"], **changes}
    return client.post(f"/drafts/{draft.id}/crm/retry", json=body, headers=bearer(user))


def _failed(box) -> DraftRecord:
    draft = box.queued()
    with box.session(box.owner) as s:
        s.scalar(select(CrmSync).where(CrmSync.draft_id == draft.id)).attempts = MAX_ATTEMPTS - 1
        s.commit()
    box.crm.fail = [DOWN]
    box.syncer().tick()
    return draft


@pytest.mark.parametrize(("path", "body"), [("approve", {}), ("edit", {"body": "Thanks, noted."})])
def test_an_approval_over_http_queues_for_the_crms_org_only(site, path, body):
    client, box = site
    mine, theirs = box.add(), box.add(OTHER_ORG)
    for draft, user in ((mine, ANA), (theirs, BEN)):
        answer = client.post(
            f"/drafts/{draft.id}/{path}", json={"expected_version": 1, **body}, headers=bearer(user)
        )
        assert answer.status_code == 200
        assert (answer.json()["draft"]["crm"] is not None) == (user == ANA)
    assert len(box.rows()) == 1 and box.rows(OTHER_ORG) == []


def test_the_page_sees_state_attempts_and_times_only(site):
    client, box = site
    draft = box.add()
    assert _get(client, draft) is None
    box.act("approve", draft)
    box.crm.fail = [DOWN]
    box.syncer().tick()
    shown = _get(client, draft)
    assert set(shown) == {
        *("version", "state", "attempts", "last_attempt_at", "next_attempt_at", "http_status"),
        *("error_code", "set_up", "may_try_again"),
    }
    assert (shown["state"], shown["attempts"], shown["http_status"]) == ("pending", 1, 500)
    assert shown["last_attempt_at"].startswith("2026-12-09T10:00:00")
    assert shown["next_attempt_at"].startswith("2026-12-09T10:01:00")


def test_an_owner_tries_a_failed_sync_again(site):
    client, box = site
    draft = _failed(box)
    before = _get(client, draft)
    assert (before["state"], before["attempts"], before["may_try_again"]) == ("failed", MAX_ATTEMPTS, True)
    after = _again(client, draft, before)
    assert after.status_code == 200
    shown = after.json()["crm"]
    assert (shown["state"], shown["attempts"], shown["may_try_again"]) == ("pending", 0, False)
    [asked] = box.audit("crm.requeued")
    assert asked.actor == f"reviewer:{ANA}"
    assert details(asked.action, asked.payload) == {"attempts": MAX_ATTEMPTS}
    assert _again(client, draft, before).status_code == 409  # the same page, pressed twice
    box.to_next_attempt()
    box.syncer().tick()
    assert box.row().state == "synced"


def test_trying_again_matches_the_contact_again_and_waits_for_the_search(site):
    """The contact may have been deleted in the CRM. What the last attempt made must be findable."""
    _, box = site
    draft = box.queued()
    with box.session(box.owner) as s:
        row = s.scalar(select(CrmSync))
        row.state, row.attempts, row.last_attempt_at = "failed", MAX_ATTEMPTS, NOW
        row.steps = {"contact": "c99", "interaction": None, "task:x": "t5"}
        version = row.version
        s.commit()
    with box.session() as s:
        args = {"org_id": ORG, "draft_id": draft.id, "expected_version": version, "actor": REVIEWER}
        service.try_again(s, **args, now=NOW + timedelta(seconds=5))
    row = box.row()
    assert row.steps == {"interaction": None, "task:x": "t5"}
    assert service.utc(row.next_attempt_at) == NOW + RETRY_AFTER[0]


def test_who_may_try_again(site, app_db):
    client, box = site
    draft = _failed(box)
    failed = _get(client, draft)
    assert _get(client, draft, CAROL)["may_try_again"] is False
    assert _again(client, draft, failed, CAROL).status_code == 403
    assert _again(client, draft, failed, BEN).status_code == 404  # another org's owner
    assert client.post(f"/drafts/{draft.id}/crm/retry", json={}).status_code == 401
    without = client_for(app_db[0], Keys())
    assert _get(without, draft)["set_up"] is False and _get(without, draft)["may_try_again"] is False
    assert _again(without, draft, failed).status_code == 409
    assert box.row().state == "failed" and box.audit("crm.requeued") == []


def test_trying_again_needs_a_failed_sync_as_the_page_showed_it(site):
    client, box = site
    draft = _failed(box)
    shown = _get(client, draft)
    assert _again(client, draft, shown, expected_version=shown["version"] - 1).status_code == 409
    never = box.add()
    assert _again(client, never, shown).status_code == 404
    with box.session() as s, pytest.raises(NotFound):
        service.try_again(
            s,
            **{"org_id": ORG, "draft_id": uuid.uuid4(), "expected_version": 1},
            **{"actor": REVIEWER, "now": NOW},
        )
    waiting = box.queued()
    answer = _again(client, waiting, _get(client, waiting))
    assert answer.status_code == 409 and "only a failed" in answer.json()["detail"]


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_owners_at_once_queue_it_once(box):
    draft = _failed(box)
    version, start, results = box.row().version, threading.Barrier(2, timeout=20), []

    def work():
        with box.session() as s:
            start.wait()
            try:
                service.try_again(
                    s,
                    **{"org_id": ORG, "draft_id": draft.id, "expected_version": version},
                    **{"actor": REVIEWER, "now": box.now},
                )
                results.append("queued")
            except Conflict:
                results.append("conflict")

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results) == ["conflict", "queued"] and len(box.audit("crm.requeued")) == 1
