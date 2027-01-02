"""Pauses and opt-outs against sends and imports, with real locks and as inbox_app (ADR 0039)."""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select, text

from app.db.models import Contact
from app.mail.fake import FakeMailProvider
from app.send import service as send_layer
from app.services import automation
from app.services import contact_import as imports
from tests.factories import NOW, ORG, OTHER_ORG, SENDER, add_contact, audit_rows, reload
from tests.pg import address, needs_postgres
from tests.test_contact_import import read
from tests.test_postgres_contact_import import (  # noqa: F401
    ACTOR,
    bound,
    contact,
    db,
    in_thread,
    preview,
    run,
    wait_until_blocked,
)
from tests.test_send_layer import approved, do_send

pytestmark = needs_postgres


def pause_org(app, paused=True, org=ORG):
    with bound(app, org) as s:
        version = automation.org_pause(s, org).version
        s.rollback()
        return automation.set_org_pause(
            s, org_id=org, paused=paused, expected_version=version, actor=ACTOR, now=NOW
        )


def pause_contact(app, message_id):
    with bound(app) as s:
        return automation.set_contact_pause(
            s, org_id=ORG, message_id=message_id, paused=True, actor=ACTOR, now=NOW
        )


def opt_out(app, message_id):
    with bound(app) as s:
        return automation.opt_out(s, org_id=ORG, message_id=message_id, actor=ACTOR, now=NOW)


STOPS = {
    "org_paused": lambda app, message_id: pause_org(app),
    "contact_paused": pause_contact,
    "opted_out": opt_out,
}


@pytest.fixture
def ready(db):  # noqa: F811
    app, owner = db
    with bound(owner) as s:
        draft = approved(s)
    return app, owner, draft, FakeMailProvider(messages=[], clock=lambda: NOW)


@pytest.mark.parametrize("stop", STOPS)
def test_a_stop_between_the_first_check_and_the_claim_waits_for_the_claim(ready, monkeypatch, stop):
    """It cannot slip in: it commits after the claim, and the second check then sees it."""
    app, owner, draft, provider = ready
    real_check, real_second, waiting = send_layer.check_consent, send_layer._still_permitted, []

    def checked_then_stopped(*args):
        result = real_check(*args)
        waiting.append(in_thread(lambda: STOPS[stop](app, draft.message_id)))
        wait_until_blocked(owner)
        with bound(owner) as s:  # not committed: the locks of the first check hold it back
            assert not automation.org_pause(s, ORG).paused
            row = s.scalar(select(Contact))
            assert not row.paused and not row.opted_out
        return result

    def after_the_stop(session, *args):
        session.commit()
        assert not isinstance(waiting[0](), Exception)
        return real_second(session, *args)

    monkeypatch.setattr(send_layer, "check_consent", checked_then_stopped)
    monkeypatch.setattr(send_layer, "_still_permitted", after_the_stop)
    with bound(app) as s:
        result = do_send(s, provider, draft)
        assert result.reason == stop and provider.sent == []
        assert reload(s, draft.id).status == "send_failed"


@pytest.mark.parametrize("stop", STOPS)
def test_a_send_that_meets_an_uncommitted_stop_waits_and_sees_it(ready, monkeypatch, stop):
    app, owner, draft, provider = ready
    real, sends = automation.record, []

    def send():
        with bound(app) as s:
            return do_send(s, provider, draft)

    def started_meanwhile(*args, **kwargs):
        if not sends:
            sends.append(in_thread(send))
            wait_until_blocked(owner)
        return real(*args, **kwargs)

    monkeypatch.setattr(automation, "record", started_meanwhile)
    STOPS[stop](app, draft.message_id)
    result = sends[0]()
    assert result.reason == stop and provider.sent == []
    with bound(owner) as s:
        assert reload(s, draft.id).status == "approved" and audit_rows(s, "send.claim") == []


@pytest.mark.parametrize("round_", range(10))
@pytest.mark.parametrize("stop", STOPS)
def test_a_stop_against_a_send_is_before_it_or_after_it(ready, stop, round_):
    """Free-running: whatever the order, a reply leaves only if the send came first, and neither side
    fails or deadlocks."""
    app, owner, draft, provider = ready

    def send():
        with bound(app) as s:
            return do_send(s, provider, draft)

    sending, stopping = in_thread(send), in_thread(lambda: STOPS[stop](app, draft.message_id))
    result, stopped = sending(), stopping()
    assert not isinstance(result, Exception) and not isinstance(stopped, Exception)
    assert len(provider.sent) == (result.outcome == "sent")
    with bound(owner) as s:
        status = reload(s, draft.id).status
    assert (result.outcome, status) in {
        ("sent", "sent"),
        *((how, state) for how in ("paused", "blocked") for state in ("approved", "send_failed")),
    }


def test_stops_sends_and_imports_at_once_do_not_deadlock(ready):
    app, owner, draft, provider = ready
    lines = [f"p{n}@example.com,no" for n in range(200)]
    reading = read("email,email consent\n" + "\n".join([*lines, f"{SENDER},yes"]) + "\n")
    digest = preview(app, reading)

    def send():
        with bound(app) as s:
            return do_send(s, provider, draft)

    work = [
        lambda: run(app, reading, digest),
        send,
        *(lambda stop=stop: stop(app, draft.message_id) for stop in STOPS.values()),
        lambda: pause_org(app, False),
    ]
    answers = [wait() for wait in [in_thread(step) for step in work]]
    expected = (imports.ImportChanged, automation.Stale)  # someone else was first
    assert [a for a in answers if isinstance(a, Exception) and not isinstance(a, expected)] == []


def test_a_pause_does_not_wait_for_an_import_or_another_orgs_send(db):  # noqa: F811
    app, owner = db
    with bound(owner) as s:
        add_contact(s)
    with bound(app) as importing, bound(app, OTHER_ORG) as sending:
        imports._lock_org(importing, ORG)
        importing.execute(select(Contact.id).with_for_update())
        automation.hold_org_pause(sending, OTHER_ORG)
        start = time.monotonic()
        assert pause_org(app)[1] is True
        assert time.monotonic() - start < 2


def test_an_opt_out_of_someone_an_import_is_adding_is_kept(ready, monkeypatch):
    """Both insert the same address. The opt-out waits for the import's row and then sets it."""
    app, owner, draft, _ = ready
    with bound(owner) as s:
        s.execute(text("DELETE FROM contacts"))
        s.commit()
    reading = read(f"email,email consent\n{SENDER},yes\n")
    digest = preview(app, reading)
    real, late = imports._audit, []

    def after_the_insert(*args):
        late.append(in_thread(lambda: opt_out(app, draft.message_id)))
        wait_until_blocked(owner)
        real(*args)

    monkeypatch.setattr(imports, "_audit", after_the_insert)
    run(app, reading, digest)
    assert late[0]() is True and contact(owner).opted_out


def test_one_org_cannot_see_or_change_the_pause_of_another(db):  # noqa: F811
    """As inbox_app, with queries that name the other org: the policies refuse, not our filters."""
    app, _ = db
    pause_org(app)
    with bound(app, OTHER_ORG) as s:
        assert automation.org_pause(s, ORG).version == 0
        assert s.execute(text("UPDATE org_automation SET paused = false")).rowcount == 0
        with pytest.raises(Exception, match="row-level security"):
            s.execute(text("INSERT INTO org_automation VALUES ('initech', true, 'r', now(), 1)"))
    with bound(app) as s:
        assert automation.org_pause(s, ORG).paused


@pytest.mark.real_migrations
def test_0018_downgrade_counts_every_org_and_keeps_the_policies(db):  # noqa: F811
    from alembic import command

    from tests.test_migrations import _config

    app, owner = db
    pause_org(app, org=OTHER_ORG)
    config = _config(address(owner.kw["bind"]).replace("%", "%%"))
    with pytest.raises(RuntimeError, match="0018: 1 orgs are paused, and 0 contacts"):
        command.downgrade(config, "0017")
    forced = text(
        "SELECT bool_and(relforcerowsecurity) FROM pg_class WHERE relname IN ('contacts', 'org_automation')"
    )
    with owner() as s:
        assert s.scalar(forced) is True
    pause_org(app, False, OTHER_ORG)
    command.downgrade(config, "0017")
    with owner() as s:
        assert s.scalar(forced) is True  # contacts; the other table is gone
    command.upgrade(config, "head")
