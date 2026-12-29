"""The background worker (task 2.5, ADR 0029): a fake model, a fake clock, no sleeping.

On Postgres the app connects as inbox_app, under row level security."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.db.models import AuditLog, DraftRecord, Message, Org, Usage
from app.db.org import bind_org
from app.domain import billing as rules
from app.domain.audit_view import details
from app.domain.queue import BACKOFF_CAP_S
from app.llm.base import LLMRateLimited, LLMRequest, LLMResponse
from app.mail.fake import FakeMailProvider
from app.services.ingest import fetch_and_store
from app.services.worker import Worker
from tests.pg import needs_postgres
from tests.test_triage_flow import ScriptedLLM, _deps

ORG, OTHER = "acme", "globex"
START = datetime(2026, 12, 1, tzinfo=UTC)


class FlakyLLM(ScriptedLLM):
    """Raises `down` for every call, or `bad` for the messages whose subject is in `broken`."""

    def __init__(self) -> None:
        super().__init__()
        self.down: Exception | None = None
        self.broken: set[str] = set()
        self.bad: Exception = httpx.ReadTimeout("slow")
        self.answered: list[str] = []  # subjects that got a draft, in order
        self.on_draft = lambda: None

    def complete(self, request: LLMRequest) -> LLMResponse:
        if self.down is not None:
            self.calls.append(request)
            raise self.down
        if any(subject in request.prompt for subject in self.broken):
            self.calls.append(request)
            raise self.bad
        response = super().complete(request)
        if request.task == "draft":
            self.answered += [w for w in request.prompt.split() if w.startswith("mail-")][:1]
            self.on_draft()
        return response


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Run:
    def __init__(self, factory, *, org: str = ORG, llm=None, **kwargs) -> None:
        self.llm = llm or FlakyLLM()
        self.clock = Clock()
        self.lines: list[str] = []
        self.worker = Worker(
            factory, _deps(self.llm), org_id=org, clock=self.clock, log=self.lines.append, **kwargs
        )
        self.waits: list[float] = []

    def step(self) -> float:
        wait = self.worker.tick()
        self.waits.append(wait)
        self.clock.now += wait
        return wait

    def steps(self, n: int) -> None:
        for _ in range(n):
            self.step()


def _seed(owner, *numbers: int, org: str = ORG) -> list:
    with owner() as s:
        bind_org(s, org)
        rows = [
            Message(
                org_id=org,
                provider="fake",
                provider_id=f"p-{n}",
                thread_id=f"t-{n}",
                sender="customer@example.com",
                subject=f"mail-{n:02d}",
                body="My table arrived damaged.",
                received_at=START + timedelta(minutes=n),
            )
            for n in numbers
        ]
        s.add_all(rows)
        s.commit()
        return [m.id for m in rows]


def _rows(owner, column, *where, org: str = ORG) -> list:
    with owner() as s:
        bind_org(s, org)
        return list(s.scalars(select(column).where(*where)))


def _statuses(owner, org: str = ORG) -> dict[str, str]:
    with owner() as s:
        bind_org(s, org)
        query = select(Message.subject, Message.triage_status).where(Message.org_id == org)
        return dict(s.execute(query).all())


def _actions(owner, prefix: str = "", org: str = ORG) -> list[str]:
    return _rows(owner, AuditLog.action, AuditLog.org_id == org, AuditLog.action.startswith(prefix), org=org)


def _count_audit(owner) -> int:
    return len(_actions(owner))


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), LLMRateLimited("limit")])
def test_an_outage_keeps_mail_waiting_and_recovery_drafts_the_backlog_in_order(app_db, error):
    factory, owner = app_db
    _seed(owner, 1, 2)
    run = Run(factory)
    run.llm.down = error
    run.steps(4)
    _seed(owner, 3)  # intake goes on
    run.steps(4)

    assert set(_statuses(owner).values()) == {"new"}
    assert _actions(owner, "worker.") == ["worker.outage_started"]
    assert len(run.llm.calls) == 8  # one call per probe, no retries
    assert run.waits[:4] == [5, 10, 20, 40]

    run.llm.down = None
    run.steps(3)
    assert run.llm.answered == ["mail-01", "mail-02", "mail-03"]
    assert set(_statuses(owner).values()) == {"drafted"}
    assert len(_rows(owner, DraftRecord.id)) == 3
    assert sorted(_actions(owner, "worker.")) == ["worker.outage_ended", "worker.outage_started"]
    shown = [details(action, payload) for action, payload in _pairs(owner) if action.startswith("worker.")]
    assert sorted(d["backlog"] for d in shown) == [2, 2]


def _pairs(owner):
    with owner() as s:
        bind_org(s, ORG)
        return s.execute(select(AuditLog.action, AuditLog.payload).where(AuditLog.org_id == ORG)).all()


def test_the_pause_is_capped_and_starts_again_after_a_recovery(app_db):
    factory, owner = app_db
    _seed(owner, 1)
    run = Run(factory)
    run.llm.down = httpx.ConnectError("refused")
    run.steps(10)
    assert run.waits[-3:] == [BACKOFF_CAP_S] * 3
    run.llm.down = None
    run.step()
    _seed(owner, 2)
    run.llm.down = httpx.ConnectError("refused")
    assert run.step() == 5


def test_a_rate_limit_waits_as_long_as_the_provider_asks(app_db):
    factory, owner = app_db
    _seed(owner, 1)
    run = Run(factory)
    request = httpx.Request("POST", "http://model.invalid")
    response = httpx.Response(429, headers={"retry-after": "90"}, request=request)
    error = LLMRateLimited("limit")
    error.__cause__ = httpx.HTTPStatusError("x", request=request, response=response)
    run.llm.down = error
    assert run.step() == 90


def test_a_timeout_outage_sends_nothing_to_a_human(app_db):
    factory, owner = app_db
    _seed(owner, 1, 2, 3)
    run = Run(factory)
    run.llm.down = httpx.ReadTimeout("slow")
    run.steps(30)
    assert set(_statuses(owner).values()) == {"new"}
    run.llm.down = None
    run.steps(3)
    assert set(_statuses(owner).values()) == {"drafted"}
    assert sorted(run.llm.answered) == ["mail-01", "mail-02", "mail-03"]


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), RuntimeError("boom")])
def test_a_bad_message_goes_to_a_human_and_blocks_nothing(app_db, error):
    factory, owner = app_db
    _seed(owner, 1, 2, 3, 4, 5)
    run = Run(factory)
    run.llm.broken, run.llm.bad = {"mail-01"}, error
    run.steps(12)
    assert _statuses(owner) == {"mail-01": "needs_human"} | {f"mail-0{n}": "drafted" for n in (2, 3, 4, 5)}
    [given_up] = [p for a, p in _pairs(owner) if a == "triage.needs_human"]
    assert given_up["failures"] == 3


def test_one_message_is_counted_once_however_often_it_is_tried(app_db):
    factory, owner = app_db
    with owner() as s:
        bind_org(s, ORG)
        s.add(Org(org_id=ORG, name="Acme"))
        s.commit()
    _seed(owner, 1)
    run = Run(factory)
    run.llm.down = httpx.ConnectError("refused")
    run.steps(5)
    run.llm.down = None
    run.step()
    assert len(_rows(owner, Usage.id)) == 1


def test_at_the_cap_the_worker_says_so_once_and_goes_on_when_there_is_room(app_db, monkeypatch):
    factory, owner = app_db
    monkeypatch.setattr(rules, "FREE_CAP", 1)
    with owner() as s:
        bind_org(s, ORG)
        s.add(Org(org_id=ORG, name="Acme"))
        s.commit()
    _seed(owner, 1, 2)
    run = Run(factory)
    run.steps(2)
    before, lines = _count_audit(owner), list(run.lines)
    run.steps(20)
    assert (_count_audit(owner), run.lines) == (before, lines)
    assert _actions(owner, "triage.capped") == ["triage.capped"]
    monkeypatch.setattr(rules, "FREE_CAP", 5)
    run.steps(1)
    assert set(_statuses(owner).values()) == {"drafted"}


def test_an_idle_or_paused_worker_writes_nothing(app_db):
    factory, owner = app_db
    run = Run(factory, fetch=_fetch(FakeMailProvider([])))
    run.steps(10)
    assert (_count_audit(owner), run.lines) == (0, [])
    _seed(owner, 1)
    run.llm.down = httpx.ConnectError("refused")
    run.steps(2)
    run.clock.now -= run.waits[-1]  # look again before the pause is over
    before, lines = _count_audit(owner), list(run.lines)
    for _ in range(10):
        run.worker.tick()
    assert (_count_audit(owner), run.lines) == (before, lines)


def _fetch(provider):
    since = START - timedelta(days=1)
    return lambda session: fetch_and_store(
        session, provider, org_id=ORG, since=since, quiet_if_unchanged=True
    )


def test_a_failing_fetch_never_stops_triage(app_db):
    factory, owner = app_db
    _seed(owner, 1, 2)

    def broken(session):
        raise ConnectionError("mail server is away")

    run = Run(factory, fetch=broken)
    run.steps(12)
    assert set(_statuses(owner).values()) == {"drafted"}
    assert [line for line in run.lines if "fetch" in line] == [
        "fetch failing error=ConnectionError; retrying"
    ]


def test_a_model_outage_never_stops_fetching(app_db):
    factory, owner = app_db
    provider = FakeMailProvider()
    since = datetime.now(UTC) - timedelta(days=3650)
    run = Run(
        factory,
        fetch=lambda s: fetch_and_store(s, provider, org_id=ORG, since=since, quiet_if_unchanged=True),
    )
    run.llm.down = httpx.ConnectError("refused")  # unreachable from the start
    run.steps(10)
    assert len(_statuses(owner)) == len(provider.messages)
    assert set(_rows(owner, Message.triage_status)) == {"new"}


def test_stopping_finishes_the_message_in_progress_and_no_more(app_db):
    factory, owner = app_db
    _seed(owner, 1, 2, 3)
    stop = threading.Event()
    run = Run(factory)
    run.llm.on_draft = stop.set
    run.worker.run(stop)
    assert _statuses(owner) == {"mail-01": "drafted", "mail-02": "new", "mail-03": "new"}


@needs_postgres
@pytest.mark.parametrize("app_db", ["postgres"], indirect=True)
def test_two_workers_draft_each_message_once_and_only_their_own_org(app_db):
    factory, owner = app_db
    numbers = range(1, 9)
    _seed(owner, *numbers)
    _seed(owner, 1, 2, org=OTHER)
    runs = [Run(factory), Run(factory)]
    barrier = threading.Barrier(len(runs))

    def work(run):
        barrier.wait()
        for _ in range(20):
            run.worker.tick()

    threads = [threading.Thread(target=work, args=(run,)) for run in runs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert set(_statuses(owner).values()) == {"drafted"}
    assert len(runs[0].llm.answered) + len(runs[1].llm.answered) == len(numbers)
    assert len(_rows(owner, DraftRecord.id, DraftRecord.org_id == ORG)) == len(numbers)
    assert set(_statuses(owner, OTHER).values()) == {"new"}
    assert _actions(owner, org=OTHER) == []
    with owner() as s:
        bind_org(s, ORG)
        assert s.scalar(select(func.count()).select_from(DraftRecord)) == len(numbers)
