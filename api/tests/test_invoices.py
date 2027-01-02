"""Invoices for the accounting program (task 2.14, ADR 0048): rules, outbox, worker and API, with the
fake program. tests/test_quickbooks.py has QuickBooks itself. On Postgres the app connects as inbox_app,
under row level security. Synthetic data only."""

from __future__ import annotations

import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.accounting.fake import FakeAccounting
from app.accounting.syncer import LOOK_EVERY_S, PAUSE_CAP_S, PAUSE_FIRST_S, InvoiceSyncer
from app.cli import worker as worker_cli
from app.config import Settings
from app.db.models import AuditLog, Extraction, Invoice
from app.db.org import bind_org
from app.domain.accounting import AccountingProblem, Receipt, SyncError, Then
from app.domain.audit_view import details
from app.domain.extraction import DocType, ExtractionStatus
from app.domain.invoices import (
    INVOICEABLE,
    LEASE,
    MAX_ATTEMPTS,
    RETRY_AFTER,
    NotInvoiceable,
    Offer,
    amount,
    customer_name,
    offer,
    retry_at,
)
from app.main import create_app
from app.services import extraction_review as review
from app.services import invoices as service
from app.services.review import Conflict, InvalidInput, NotFound
from tests.factories import FIELD_VALUES, NOW, ORG, OTHER_ORG, REVIEWER, add_extraction
from tests.pg import needs_postgres
from tests.signin import ANA, BEN, Keys, bearer, client_for
from tests.test_automation import CAROL, world  # noqa: F401

ENV = {
    "QUICKBOOKS_CLIENT_ID": "ABmadeUpClientId",
    "QUICKBOOKS_CLIENT_SECRET": "madeUpClientSecret",
    "QUICKBOOKS_COMPANY_ID": "9130350000000001",
    "QUICKBOOKS_ORG_ID": ORG,
}
NAME, NUMBER = "Maple & Co", "INV-2026-1107"
# No value, and no id of the accounting program, may reach a log line or an audit row.
VALUES = (NAME, "Acme Supplies", NUMBER, "1240", "2026-11-09", "2026-12-09", "'c1'", "'i1'", "1001")


def problem(error=SyncError.TIMEOUT, then=Then.RETRY, **kw) -> AccountingProblem:
    return AccountingProblem(error, then, **kw)


class Killed(BaseException):
    """The process dies here."""


class Box:
    def __init__(self, app, owner) -> None:
        self.app, self.owner = app, owner
        self.now, self.clock = NOW, 1000.0
        self.lines: list[str] = []
        self.program = FakeAccounting()

    def session(self, factory=None, org=ORG):
        s = (factory or self.app)()
        bind_org(s, org)
        return s

    def add(self, org=ORG, *, status="approved", **kw) -> Extraction:
        with self.session(self.owner, org) as s:
            return add_extraction(s, org_id=org, status=status, **kw)

    def confirm(self, x, *, version=None, customer=NAME, org=ORG):
        with self.session(org=org) as s:
            return service.confirm(
                s,
                **{"org_id": org, "extraction_id": x.id, "customer": customer},
                **{"expected_version": version or x.version, "actor": REVIEWER, "now": self.now},
            )

    def confirmed(self, org=ORG, **kw) -> Extraction:
        x = self.add(org, **kw)
        self.confirm(x, org=org)
        return x

    def again(self, customer=NAME, **changes):
        row = self.row()
        with self.session() as s:
            service.try_again(
                s,
                **{"org_id": ORG, "extraction_id": row.extraction_id, "invoice_id": row.id},
                **{"expected_version": row.version, "customer": customer, "actor": REVIEWER},
                **{"now": self.now, **changes},
            )

    def reopen(self, x):
        with self.session() as s:
            review.reopen(
                s, org_id=ORG, extraction_id=x.id, reviewer=REVIEWER, expected_version=1, now=self.now
            )

    def correct(self, x, **fields):
        with self.session() as s:
            review.correct(
                s,
                **{"org_id": ORG, "extraction_id": x.id, "reviewer": REVIEWER, "expected_version": 2},
                **{"now": self.now, "fields": fields, "doc_type": None},
            )

    def syncer(self, program=None, org=ORG) -> InvoiceSyncer:
        return InvoiceSyncer(
            self.app,
            program or self.program,
            org_id=org,
            now=lambda: self.now,
            clock=lambda: self.clock,
            log=self.lines.append,
        )

    def rows(self, org=ORG) -> list[Invoice]:
        with self.session(self.owner, org) as s:
            return list(s.scalars(select(Invoice).where(Invoice.org_id == org).order_by(Invoice.created_at)))

    def row(self, org=ORG) -> Invoice:
        [row] = self.rows(org)
        return row

    def audit(self, action="invoice.", org=ORG) -> list[AuditLog]:
        with self.session(self.owner, org) as s:
            query = select(AuditLog).where(AuditLog.org_id == org, AuditLog.action.startswith(action))
            return list(s.scalars(query.order_by(AuditLog.created_at)))

    def outcomes(self) -> list[tuple]:
        return [(a.payload["attempt"], a.payload["outcome"]) for a in self.audit("invoice.attempt")]

    def once(self, step: str, what, when="before"):
        """`what` is raised, or called, the next time the program gets to `step`."""

        def hook(name):
            if name == step:
                setattr(self.program, when, lambda _: None)
                if isinstance(what, BaseException):
                    raise what
                what()

        setattr(self.program, when, hook)


@pytest.fixture
def box(app_db):
    return Box(*app_db)


# --- the rules ------------------------------------------------------------------------------------


def _fields(**values) -> list[dict]:
    return [{"name": k, "value": v} for k, v in {**FIELD_VALUES, **values}.items()]


@pytest.mark.parametrize("doc_type", DocType)
@pytest.mark.parametrize("status", ExtractionStatus)
def test_only_a_checked_invoice_can_become_one(status, doc_type):
    got = offer(status, doc_type, _fields())
    assert isinstance(got, Offer) is (doc_type == "invoice" and status in INVOICEABLE)
    assert set(INVOICEABLE) == {"validated", "approved", "corrected"}


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"total": None}, "no_total"),
        ({"total": "a lot"}, "no_total"),
        ({"total": "0"}, "no_total"),
        ({"total": "10.005"}, "no_total"),
        ({"currency": None}, "no_currency"),
        ({"currency": "XXX"}, "no_currency"),
        ({"due_date": "soon"}, "bad_date"),
    ],
)
def test_it_needs_a_total_a_currency_and_real_dates(fields, why):
    assert offer("approved", "invoice", _fields(**fields)) is NotInvoiceable(why)


def test_the_offer_holds_the_documents_values_exactly():
    got = offer("corrected", "invoice", _fields(total="1,240.10", due_date=None, vendor=" Acme\t Supplies "))
    assert got == Offer("Acme Supplies", NUMBER, date(2026, 11, 9), None, Decimal("1240.10"), "USD")
    assert str(got.total) == "1240.10" and "1240" not in repr(got)


@pytest.mark.parametrize(
    ("text", "exact"),
    [
        *(("0.01", "0.01"), ("0.1", "0.10"), ("19.99", "19.99"), ("1,234,567.89", "1234567.89")),
        *(("9999999999.99", "9999999999.99"), ("100", "100.00"), ("2.500", "2.50")),
        *(("10000000000", None), ("1e3", "1000.00"), ("NaN", None), ("-5", None), ("", None), (None, None)),
    ],
)
def test_amounts_are_exact_to_the_cent(text, exact):
    got = amount(text)
    assert got == (None if exact is None else Decimal(exact))
    assert got is None or str(got) == exact


def test_a_customer_name_is_one_line_without_a_colon():
    assert customer_name("  Adam's \t Candy  Shop\n") == "Adam's Candy Shop"
    for bad in ("", "  ", "Parent:Child", "a\x00b", "x" * 501):
        with pytest.raises(ValueError) as caught:
            customer_name(bad)
        assert not bad.strip() or bad not in str(caught.value)


def test_the_pauses_grow_and_last_about_a_day():
    assert list(RETRY_AFTER) == sorted(set(RETRY_AFTER)) and len(RETRY_AFTER) + 1 == MAX_ATTEMPTS
    assert timedelta(hours=20) < sum(RETRY_AFTER, timedelta()) < timedelta(hours=28)
    assert retry_at(MAX_ATTEMPTS, NOW) is None
    assert retry_at(1, NOW, wait_s=600) == NOW + timedelta(minutes=10)


# --- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ENV)
@pytest.mark.parametrize("value", ["", "two words!"])
def test_half_or_wrongly_set_up_is_a_start_error_that_shows_no_value(name, value):
    with pytest.raises(ValueError, match=name) as caught:
        Settings.from_env({**ENV, name: value})
    assert not any(v in str(caught.value) for v in (*ENV.values(), "two words!") if v != ORG)


def test_settings_show_no_secret_and_are_for_one_org():
    settings = Settings.from_env(ENV)
    assert settings.makes_invoices(ORG) and not settings.makes_invoices(OTHER_ORG)
    shown = repr(settings) + repr(settings.quickbooks)
    assert not any(v in shown for k, v in ENV.items() if k != "QUICKBOOKS_ORG_ID")
    assert settings.quickbooks.token_path.parent.name == ".secrets"
    assert Settings.from_env({}).quickbooks is None


def test_the_public_demo_has_no_route_and_makes_no_invoice():
    settings = Settings.from_env({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "x" * 32})
    assert settings.quickbooks is None and not settings.makes_invoices(ORG)
    assert not any("invoice" in getattr(r, "path", "") for r in create_app(settings).routes)


# --- a person's decision --------------------------------------------------------------------------


def test_nothing_is_created_without_a_decision(box):
    x = box.add(status="validated")
    assert box.syncer().tick() == LOOK_EVERY_S
    assert box.rows() == [] and box.program.calls == []
    box.confirm(x)
    row = box.row()
    assert (row.state, row.attempts, row.confirmed_by) == ("pending", 0, REVIEWER)
    assert (row.customer_name, row.number, row.total, row.currency) == (NAME, NUMBER, Decimal("1240"), "USD")
    [said] = box.audit()
    assert said.actor == REVIEWER
    shown = {"extraction_version": 1, "name_changed": True}
    assert said.payload == {"org_id": ORG, "invoice_id": str(row.id), **shown}
    assert details("invoice.confirmed", said.payload) == shown


@pytest.mark.parametrize("status", sorted(set(ExtractionStatus) - set(INVOICEABLE)))
def test_an_unchecked_extraction_is_refused(box, status):
    x = box.add(status=status)
    with pytest.raises(Conflict):
        box.confirm(x)
    with pytest.raises(Conflict):
        box.confirm(box.add(doc_type="quote"))
    assert box.rows() == [] and box.audit() == []


def test_the_decision_is_about_what_the_person_saw(box):
    x = box.add()
    with pytest.raises(Conflict):
        box.confirm(x, version=2)
    with pytest.raises(InvalidInput):
        box.confirm(x, customer=" ")
    with pytest.raises(NotFound):
        box.confirm(x, org=OTHER_ORG)
    assert box.rows() == []


def test_an_extraction_gets_at_most_one_invoice(box):
    x = box.confirmed()
    with pytest.raises(Conflict, match="already"):
        box.confirm(x)
    box.syncer().tick()
    with pytest.raises(Conflict, match="already"):
        box.confirm(x)
    assert len(box.rows()) == len(box.program.invoices) == 1


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_presses_at_once_make_one_invoice(box, monkeypatch):
    """Both have looked and found none before either writes."""
    x, both, real = box.add(), threading.Barrier(2, timeout=20), service._insert
    monkeypatch.setattr(service, "_insert", lambda *a, **kw: (both.wait(), real(*a, **kw))[1])
    results = []

    def press():
        try:
            box.confirm(x)
            results.append("queued")
        except Conflict:
            results.append("conflict")

    _run(press, press)
    assert sorted(results) == ["conflict", "queued"]
    assert len(box.rows()) == len(box.audit("invoice.confirmed")) == 1


def _run(*work):
    threads = [threading.Thread(target=w) for w in work]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)


# --- the worker -----------------------------------------------------------------------------------


def test_the_invoice_is_created_as_confirmed(box):
    box.confirmed(values={"total": "1,240.10"})
    assert box.syncer().tick() == 0.0
    assert box.program.calls == ["customer", "create_invoice"]
    [(receipt, sent, customer)] = box.program.invoices.values()
    assert str(sent.total) == "1240.10" and (sent.customer_name, customer) == (NAME, "c1")
    row = box.row()
    assert (row.state, row.attempts, row.invoice_external_id) == ("synced", 1, "i1")
    assert (row.customer_external_id, row.external_number) == ("c1", "1001")
    assert row.external_total == row.total == Decimal("1240.10")
    assert box.outcomes() == [(1, "synced")]
    [end] = box.audit("invoice.synced")
    assert details(end.action, end.payload) == {
        **{"extraction_version": 1, "attempts": 1, "found_earlier": False, "total_differs": False}
    }
    assert box.syncer().tick() == LOOK_EVERY_S


def test_a_total_that_the_program_changed_is_told(box, monkeypatch):
    box.confirmed()
    taxed = Receipt("i9", "1001", Decimal("1339.20"))
    monkeypatch.setattr(box.program, "create_invoice", lambda *a: taxed)
    box.syncer().tick()
    assert (box.row().state, box.row().external_total) == ("synced", Decimal("1339.20"))
    assert box.audit("invoice.synced")[0].payload["total_differs"] is True


def test_no_transaction_is_open_during_a_call(box):
    """Another write to the row goes through at once, in the middle of the calls."""
    box.confirmed()
    seen = []

    def look(step):
        with box.session(box.owner) as s:
            seen.append((step, s.scalar(select(Invoice.state))))
            s.add(AuditLog(org_id=ORG, actor="t", action="t", entity="t", payload={}))
            s.commit()

    box.program.before = look
    box.syncer().tick()
    assert seen == [("customer", "sending"), ("create_invoice", "sending")]


@pytest.mark.parametrize("when", ["before the claim", "after the claim", "after the customer"])
@pytest.mark.parametrize("change", ["reopened", "status alone"])
def test_an_extraction_that_changed_gets_no_invoice(box, monkeypatch, when, change):
    x = box.confirmed(status="validated")

    def apply():
        if change == "reopened":
            return box.reopen(x)
        with box.session(box.owner) as s:
            s.get(Extraction, x.id).status = "rejected"
            s.commit()

    if when == "before the claim":
        apply()
    elif when == "after the claim":
        real = service.claim_next
        monkeypatch.setattr(service, "claim_next", lambda *a: (real(*a), apply())[0])
    else:
        box.once("customer", apply, "after")
    box.syncer().tick()
    assert box.program.invoices == {} and box.row().state == "cancelled"
    assert len(box.audit("invoice.cancelled")) == 1 and box.outcomes() == []


def test_a_cancelled_one_is_confirmed_again_in_the_same_row(box):
    x = box.confirmed(status="validated")
    box.reopen(x)
    box.syncer().tick()
    with pytest.raises(Conflict):
        box.confirm(x, version=2)  # it needs review
    box.correct(x, total="99.90")
    first = box.row()
    box.confirm(x, version=3)
    box.syncer().tick()
    row = box.row()
    assert row.id == first.id and (row.state, row.total) == ("synced", Decimal("99.90"))
    assert len(box.program.invoices) == 1


RETRIED = [
    *(problem(e) for e in (SyncError.TIMEOUT, SyncError.CONNECT_FAILED, SyncError.NETWORK_ERROR)),
    *(problem(SyncError.SERVER_ERROR, http_status=s) for s in (500, 503)),
    problem(SyncError.REDIRECTED, http_status=302),
]


@pytest.mark.parametrize("step", ["customer", "create_invoice"])
@pytest.mark.parametrize("what", RETRIED, ids=str)
def test_it_is_tried_again_with_growing_pauses_until_failed(box, step, what):
    box.confirmed()

    def refuse(name):
        if name == step:
            raise what

    box.program.before = refuse
    syncer = box.syncer()
    for n, pause in enumerate([*RETRY_AFTER, None], start=1):
        assert syncer.tick() == 0.0
        row = box.row()
        assert (row.attempts, row.error_code, row.http_status) == (n, what.error, what.http_status)
        assert row.state == ("pending" if pause else "failed")
        if pause:
            box.now += pause - timedelta(seconds=1)
            assert syncer.tick() == LOOK_EVERY_S
            box.now += timedelta(seconds=1)
    assert box.outcomes() == [(n, "will_retry") for n in range(1, MAX_ATTEMPTS)] + [(MAX_ATTEMPTS, "failed")]
    assert [a.payload["attempts"] for a in box.audit("invoice.failed")] == [MAX_ATTEMPTS]
    box.now += timedelta(days=9)
    assert syncer.tick() == LOOK_EVERY_S and box.program.invoices == {}


def test_a_problem_for_a_person_stops_that_job_only(box):
    box.confirmed()
    box.now += timedelta(seconds=1)
    box.confirm(box.add(), customer="Another")
    box.program.taken = {NAME}
    syncer = box.syncer()
    assert syncer.tick() == syncer.tick() == 0.0
    first, second = box.rows()
    assert (first.state, first.attempts, first.error_code) == ("failed", 1, "customer_name_taken")
    assert first.request_round == 1  # a clear no: the next request is a new one
    assert second.state == "synced"


def test_a_rate_limit_holds_up_the_whole_step(box):
    box.confirmed()
    box.confirm(box.add(), customer="Another")
    box.once("customer", problem(SyncError.RATE_LIMITED, http_status=429, wait_s=60))
    syncer = box.syncer()
    assert syncer.tick() == 60.0
    box.clock += 59
    assert syncer.tick() == 1.0 and box.program.calls == ["customer"]
    box.clock += 1
    assert syncer.tick() == 0.0 and {r.state for r in box.rows()} == {"pending", "synced"}


# --- an ended connection --------------------------------------------------------------------------


def test_without_a_connection_nothing_is_claimed_and_no_attempt_is_used(box):
    box.confirmed()
    box.program.connected = False
    syncer = box.syncer()
    pauses = []
    for _ in range(8):
        pauses.append(syncer.tick())
        box.clock += pauses[-1]
        box.now += timedelta(seconds=pauses[-1])
    assert pauses[0] == PAUSE_FIRST_S and pauses[-1] == PAUSE_CAP_S and pauses == sorted(pauses)
    row = box.row()
    assert (row.state, row.attempts, row.error_code) == ("pending", 0, "not_connected")
    [paused] = box.audit("invoice.paused")  # once, not at every look
    assert details(paused.action, paused.payload) == {"waiting": 1, "error_code": "not_connected"}
    assert len(box.lines) == 1 and "renew the connection" in box.lines[0]

    box.program.connected = True
    assert syncer.tick() == 0.0
    assert (box.row().state, box.row().attempts, box.row().error_code) == ("synced", 1, None)


@pytest.mark.parametrize("step", ["customer", "create_invoice"])
def test_a_connection_that_ends_during_a_job_gives_the_attempt_back(box, step):
    box.confirmed()
    box.once(step, problem(SyncError.CONNECTION_ENDED, Then.PAUSE, http_status=401))
    syncer = box.syncer()
    assert syncer.tick() == PAUSE_FIRST_S
    row = box.row()
    assert (row.state, row.attempts, row.error_code) == ("pending", 0, "connection_ended")
    assert box.outcomes() == [(1, "paused")]
    box.clock += PAUSE_FIRST_S
    syncer.tick()
    assert (box.row().state, len(box.program.invoices)) == ("synced", 1)


# --- no doubles -----------------------------------------------------------------------------------


def _after_lease(box):
    box.now += LEASE - timedelta(seconds=1)
    assert box.syncer().tick() == LOOK_EVERY_S
    box.now += timedelta(seconds=1)
    assert box.syncer().tick() == 0.0


@pytest.mark.parametrize(
    ("step", "when", "then"),
    [
        ("customer", "before", ["customer", "customer", "create_invoice"]),
        ("customer", "after", ["customer", "customer", "create_invoice"]),
        ("create_invoice", "before", ["customer", "create_invoice", "find_invoice", "create_invoice"]),
        ("create_invoice", "after", ["customer", "create_invoice", "find_invoice"]),
    ],
)
def test_a_crash_at_any_step_makes_no_second_invoice(box, step, when, then):
    box.confirmed()
    box.once(step, Killed(), when)
    with pytest.raises(Killed):
        box.syncer().tick()
    assert box.row().state == "sending"
    _after_lease(box)
    assert box.program.calls == then
    assert (len(box.program.customers), len(box.program.invoices)) == (1, 1)
    assert box.outcomes() == [(1, "unknown"), (2, "synced")]
    assert box.audit("invoice.attempt")[0].payload["error_code"] == "worker_stopped"


@pytest.mark.parametrize("name", ["claim_next", "store_customer", "begin_create", "finish"])
def test_a_crash_right_after_each_commit_makes_no_second_invoice(box, monkeypatch, name):
    box.confirmed()
    real = getattr(service, name)

    def die(*args, **kw):
        real(*args, **kw)
        raise Killed

    monkeypatch.setattr(service, name, die)
    with pytest.raises(Killed):
        box.syncer().tick()
    monkeypatch.setattr(service, name, real)
    if name != "finish":
        _after_lease(box)
    assert box.row().state == "synced" and len(box.program.invoices) == 1


def test_a_lost_answer_is_looked_for_and_not_sent_again(box):
    box.confirmed()
    box.once("create_invoice", problem(), "after")
    syncer = box.syncer()
    syncer.tick()
    assert (box.row().state, box.row().error_code) == ("pending", "timeout")
    box.now += RETRY_AFTER[0]
    syncer.tick()
    assert box.program.calls == ["customer", "create_invoice", "find_invoice"]
    assert (box.row().state, box.row().invoice_external_id) == ("synced", "i1")
    assert box.audit("invoice.synced")[0].payload["found_earlier"] is True


def test_a_lost_answer_is_found_also_if_the_extraction_changed_since(box):
    x = box.confirmed(status="validated")
    box.once("create_invoice", problem(), "after")
    box.syncer().tick()
    box.reopen(x)
    box.now += RETRY_AFTER[0]
    box.syncer().tick()
    assert box.row().state == "synced"  # it exists there, and this says so
    box.correct(x, total="5.00")
    with pytest.raises(Conflict):
        box.confirm(x, version=3)


def test_the_customer_stays_fixed_once_an_invoice_may_exist(box):
    box.confirmed()
    box.program.before = lambda step: (_ for _ in ()).throw(problem()) if step == "create_invoice" else None
    for pause in (*RETRY_AFTER, timedelta()):
        box.syncer().tick()
        box.now += pause
    assert box.row().state == "failed"
    with pytest.raises(Conflict, match="customer"):
        box.again(customer="Another")
    box.program.before = lambda step: None
    box.again()
    box.syncer().tick()
    assert box.row().state == "synced" and box.program.calls[-2:] == ["find_invoice", "create_invoice"]


def test_a_crash_in_the_last_attempt_ends_it(box):
    box.confirmed()
    with box.session(box.owner) as s:
        row = s.scalar(select(Invoice))
        row.state, row.attempts, row.claimed_at = "sending", MAX_ATTEMPTS, NOW - LEASE
        s.commit()
    box.syncer().tick()
    assert (box.row().state, box.row().error_code) == ("failed", "worker_stopped")
    assert box.outcomes() == [(MAX_ATTEMPTS, "failed")] and len(box.audit("invoice.failed")) == 1


@pytest.mark.parametrize("step", ["customer", "create_invoice"])
def test_a_worker_that_comes_back_after_its_lease_changes_nothing(box, step):
    box.confirmed()

    def another_worker_takes_over():
        box.now += LEASE
        box.syncer().tick()

    box.once(step, another_worker_takes_over, "after")
    box.syncer().tick()
    assert box.row().state == "synced" and len(box.program.invoices) == 1
    assert len(box.audit("invoice.synced")) == 1
    assert "ran out" in box.lines[-1] or "had run out" in box.lines[-1]


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_at_once_create_each_invoice_once(box):
    for _ in range(12):
        box.confirmed()
    start, errors = threading.Barrier(2, timeout=20), []

    def work():
        try:
            syncer = box.syncer()
            start.wait()
            while syncer.tick() == 0.0:
                pass
        except BaseException as exc:
            errors.append(exc)

    _run(work, work)
    assert errors == [] and box.program.calls.count("create_invoice") == 12
    assert {(r.state, r.attempts) for r in box.rows()} == {("synced", 1)}


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_that_chose_the_same_row_make_one_claim(box, monkeypatch):
    box.confirmed()
    both_read, real, claims = threading.Barrier(2, timeout=20), service._write, []
    waited = threading.local()

    def write(*args, **kwargs):
        if not getattr(waited, "done", False):
            waited.done = True
            both_read.wait()
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "_write", write)

    def work():
        with box.session() as s:
            claims.append(service.claim_next(s, ORG, NOW))

    _run(work, work)
    assert len([c for c in claims if c]) == 1 and box.row().attempts == 1


# --- orgs, the database, logs ---------------------------------------------------------------------


def test_one_orgs_worker_never_touches_another_org(box):
    box.confirmed(OTHER_ORG)
    box.program.connected = False  # nor is it marked as waiting
    assert box.syncer().tick() == LOOK_EVERY_S
    assert (box.row(OTHER_ORG).state, box.row(OTHER_ORG).version) == ("pending", 1)


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_the_database_hides_another_orgs_invoices_from_inbox_app(box):
    box.confirmed()
    box.confirmed(OTHER_ORG)
    with box.session() as s:
        assert [d.org_id for d in s.scalars(select(Invoice))] == [ORG]
        assert s.query(Invoice).update({"attempts": 9}) == 1
        s.rollback()


def test_a_broken_database_pauses_this_step_only(box, monkeypatch):
    box.confirmed()

    def broken(*args):
        raise RuntimeError("made-up words with a secret")

    monkeypatch.setattr(service, "claim_next", broken)
    syncer = box.syncer()
    assert syncer.tick() == 5.0 and syncer.tick() == 5.0
    assert box.lines == ["invoices paused error=RuntimeError; retrying"]


def test_no_value_reaches_a_log_line_or_an_audit_row(box, caplog):
    box.confirmed()
    box.once("create_invoice", problem(), "after")
    box.syncer().tick()
    box.now += RETRY_AFTER[0]
    box.syncer().tick()
    box.confirm(box.add(), customer="Another")
    box.program.connected = False
    box.syncer().tick()
    rows = box.audit()
    told = "\n".join([*box.lines, caplog.text, *(f"{a.entity} {a.payload}" for a in rows)])
    assert {a.action.split(".")[1] for a in rows} == {"confirmed", "attempt", "synced", "paused"}
    ids = {str(r.id) for r in box.rows()} | {str(r.extraction_id) for r in box.rows()}
    for known in ids:
        told = told.replace(known, "")
    assert [v for v in VALUES if v in told] == []


# --- the worker's flag ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "args", "said"),
    [
        ({}, [], "QUICKBOOKS_"),
        (ENV, ["--org", OTHER_ORG], "another org"),
        ({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "x" * 32}, [], "DEMO_MODE"),
    ],
)
def test_the_worker_refuses_to_start_if_it_could_not_create_invoices(monkeypatch, env, args, said):
    for name, value in {**env, "DATABASE_URL": "sqlite://"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=said):
        worker_cli.main([*args, "--sync-invoices"])


@pytest.mark.parametrize("flag", [True, False])
def test_the_flag_is_off_by_default_and_shows_no_setting(monkeypatch, capsys, flag):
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
    worker_cli.main(["--org", ORG, *(["--sync-invoices"] if flag else [])])
    out = capsys.readouterr().out
    assert (made["account"] is not None) is flag and f"sync_invoices={'on' if flag else 'off'}" in out
    assert not any(v in out for k, v in ENV.items() if k != "QUICKBOOKS_ORG_ID")


# --- the API --------------------------------------------------------------------------------------


@pytest.fixture
def site(world, app_db):  # noqa: F811
    """(client with QuickBooks set up for acme, box). Ana owns acme, Carol reviews, Ben owns globex."""
    return client_for(app_db[0], Keys(), **ENV), Box(*app_db)


def _get(client, x, user=ANA):
    return client.get(f"/extractions/{x.id}", headers=bearer(user)).json()["invoicing"]


def _press(client, x, user=CAROL, **changes):
    body = {"expected_version": 1, "customer_name": NAME, **changes}
    return client.post(f"/extractions/{x.id}/invoice", json=body, headers=bearer(user))


def _again(client, x, user=ANA, **changes):
    invoice = _get(client, x)["invoice"]
    body = {"invoice_id": invoice["id"], "expected_version": invoice["version"], "customer_name": NAME}
    return client.post(f"/extractions/{x.id}/invoice/retry", json={**body, **changes}, headers=bearer(user))


def test_a_reviewer_sees_the_values_and_confirms(site):
    client, box = site
    x = box.add()
    values = {
        **{"customer_name": "Acme Supplies", "number": NUMBER, "issue_date": "2026-11-09"},
        **{"due_date": "2026-12-09", "total": "1240.00", "currency": "USD"},
    }
    assert _get(client, x, CAROL) == {"here": True, "offer": values, "name_fixed": False, "invoice": None}
    assert box.rows() == []  # looking creates nothing
    got = _press(client, x)
    assert got.status_code == 200
    panel = got.json()["invoicing"]
    assert panel["offer"] is None and panel["invoice"]["values"] == {**values, "customer_name": NAME}
    assert (panel["invoice"]["state"], panel["invoice"]["attempts"]) == ("pending", 0)
    assert _press(client, x).status_code == 409

    box.syncer().tick()
    invoice = _get(client, x)["invoice"]
    assert (invoice["state"], invoice["external_number"], invoice["attempts"]) == ("synced", "1001", 1)
    assert invoice["external_total"] is None and invoice["may_try_again"] is False
    assert "external_id" not in str(invoice) and invoice["last_attempt_at"]


@pytest.mark.parametrize(
    ("made", "body", "status"),
    [
        ({"status": "needs_review"}, {}, 409),
        ({"status": "rejected"}, {}, 409),
        ({"doc_type": "quote"}, {}, 409),
        ({"values": {"currency": None}}, {}, 409),
        ({}, {"expected_version": 2}, 409),
        ({}, {"customer_name": " "}, 422),
        ({}, {"customer_name": "a:b"}, 422),
        ({}, {"total": "1.00"}, 422),  # nothing else can be changed
    ],
)
def test_what_cannot_be_confirmed(site, made, body, status):
    client, box = site
    x = box.add(**made)
    assert made == {} or _get(client, x)["offer"] is None
    assert _press(client, x, **body).status_code == status
    assert box.rows() == []


def test_who_may_confirm_and_try_again(site, app_db):
    client, box = site
    x = box.add()
    assert _press(client, x, BEN).status_code == 404
    assert client.post(f"/extractions/{x.id}/invoice", json={}).status_code == 401
    without = client_for(app_db[0], Keys())
    assert _press(without, x).status_code == 409 and _get(without, x) is None
    _press(client, x)
    box.program.taken = {NAME}
    box.syncer().tick()
    assert _get(client, x)["invoice"]["may_try_again"] is True
    assert _get(client, x, CAROL)["invoice"]["may_try_again"] is False
    assert _again(client, x, CAROL).status_code == 403
    assert _again(client, x, BEN).status_code == 404
    there = _get(without, x)
    assert there["here"] is False and there["invoice"]["may_try_again"] is False


def test_an_owner_tries_a_failed_one_again_with_another_name(site):
    client, box = site
    x = box.add()
    _press(client, x)
    assert _again(client, x).status_code == 409  # it has not failed
    box.program.taken = {NAME}
    box.syncer().tick()
    assert _get(client, x)["invoice"]["error_code"] == "customer_name_taken"
    assert _again(client, x, expected_version=99).status_code == 409
    assert _again(client, x, invoice_id=str(uuid.uuid4())).status_code == 409
    assert _again(client, x, customer_name=" ").status_code == 422
    got = _again(client, x, customer_name="Maple & Co (customer)")
    assert got.status_code == 200 and got.json()["invoicing"]["invoice"]["attempts"] == 0
    box.syncer().tick()
    assert box.row().state == "synced" and list(box.program.customers) == ["Maple & Co (customer)"]
    [asked] = box.audit("invoice.requeued")
    assert asked.actor == f"reviewer:{ANA}"
    assert details(asked.action, asked.payload) == {
        **{"extraction_version": 1, "attempts": 1, "name_changed": True}
    }
