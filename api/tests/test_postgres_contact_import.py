"""The CSV import against real row locks, with the schema from Alembic and as inbox_app (ADR 0036)."""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import event, select, text

from app.db.models import AuditLog, Contact
from app.db.org import bind_org
from app.db.session import make_sessionmaker
from app.mail.fake import FakeMailProvider
from app.send import service as send_layer
from app.services import contact_import as service
from tests.factories import NOW, ORG, OTHER_ORG, SENDER, add_contact, audit_rows, reload
from tests.pg import address, needs_postgres
from tests.test_contact_import import read
from tests.test_send_layer import approved, do_send

pytestmark = needs_postgres
ACTOR = "reviewer:ana"


@pytest.fixture
def db(app_db):
    app, owner = app_db
    if app.kw["bind"].dialect.name != "postgresql":
        pytest.skip("row locks need Postgres")
    return app, owner


def bound(factory, org=ORG):
    session = factory()
    bind_org(session, org)
    return session


def preview(app, reading, org=ORG) -> str:
    with bound(app, org) as s:
        return service.preview(s, org_id=org, reading=reading, now=NOW).digest


def run(app, reading, digest, org=ORG):
    with bound(app, org) as s:
        return service.run(s, org_id=org, reading=reading, expected=digest, actor=ACTOR, now=NOW)


def in_thread(work):
    """Start `work`; the returned function waits for its result or its exception."""
    box: list = []

    def target():
        try:
            box.append(work())
        except Exception as exc:
            box.append(exc)

    thread = threading.Thread(target=target)
    thread.start()

    def result():
        thread.join(timeout=30)
        assert box, "still running"
        return box[0]

    return result


def wait_until_blocked(owner) -> None:
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE usename = 'inbox_app' AND wait_event_type = 'Lock'"
    )
    for _ in range(200):
        with owner() as s:
            if s.scalar(query):
                return
        time.sleep(0.02)
    raise AssertionError("nothing waits for a lock")


def contact(owner, email=SENDER, org=ORG) -> Contact | None:
    with bound(owner, org) as s:
        return s.scalar(select(Contact).where(Contact.org_id == org, Contact.email == email))


# --- how long the locks are held


def test_2000_rows_hold_the_locks_for_seconds_at_most_and_in_few_statements(db, capsys):
    app, owner = db
    with bound(owner) as s:
        s.add_all(
            Contact(org_id=ORG, email=f"p{i}@example.com", consents=["sms"], phone=f"+1415{i:07d}")
            for i in range(1000)
        )
        s.commit()
    lines = [f"p{i}@example.com,Person {i},+1628{i:07d},yes,yes,2026-11-03" for i in range(2000)]
    reading = read("email,name,phone,email consent,sms consent,last contact\n" + "\n".join(lines))
    digest = preview(app, reading)

    engine, statements, times = app.kw["bind"], [], {}

    def executed(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
        if "pg_advisory_xact_lock" in statement:
            times["locked"] = time.monotonic()

    def committed(conn):
        times["asked_to_commit"] = time.monotonic()

    event.listen(engine, "after_cursor_execute", executed)
    event.listen(engine, "commit", committed)
    try:
        result = run(app, reading, digest)
    finally:
        event.remove(engine, "after_cursor_execute", executed)
        event.remove(engine, "commit", committed)
    returned = time.monotonic()

    assert (result.counts["new"], result.counts["updated"]) == (1000, 1000)
    held = returned - times["locked"]  # until the commit has come back
    with capsys.disabled():
        print(f"\n2,000 rows: locks held {held:.2f} s, {len(statements)} statements")
    assert held < 3
    assert len(statements) < 25
    with bound(owner) as s:
        assert len(s.scalars(select(AuditLog.id)).all()) == 2001


# --- timeouts


@pytest.mark.parametrize("lock", ["the import lock", "a contact"])
def test_a_lock_held_too_long_ends_the_import_and_the_timeout_ends_with_it(db, monkeypatch, lock):
    app, owner = db
    monkeypatch.setattr(service, "LOCK_TIMEOUT_MS", 200)
    with bound(owner) as s:
        add_contact(s)
    reading = read(f"email,name\n{SENDER},Maria\n")
    digest = preview(app, reading)
    with bound(owner) as holder, bound(app) as s:
        if lock == "a contact":
            holder.execute(select(Contact.id).where(Contact.email == SENDER).with_for_update())
        else:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(:c, hashtext(:o))"), {"c": service._LOCK_CLASS, "o": ORG}
            )
        start = time.monotonic()
        with pytest.raises(service.ImportBusy) as busy:
            service.run(s, org_id=ORG, reading=reading, expected=digest, actor=ACTOR, now=NOW)
        assert time.monotonic() - start < 2
        assert busy.value.__context__ is None and busy.value.__cause__ is None
        assert s.scalar(text("SHOW lock_timeout")) == "0"
        assert s.scalar(text("SHOW statement_timeout")) == "0"
    assert contact(owner).name is None
    run(app, reading, digest)
    assert contact(owner).name == "Maria"


def test_the_timeouts_do_not_outlive_an_import_that_worked(db):
    app, _ = db
    reading = read("email\nana@example.com\n")
    digest = preview(app, reading)
    with bound(app) as s:
        service.run(s, org_id=ORG, reading=reading, expected=digest, actor=ACTOR, now=NOW)
        assert s.scalar(text("SHOW lock_timeout")) == "0"
        assert s.scalar(text("SHOW statement_timeout")) == "0"


# --- races


def test_an_opt_out_committed_while_the_import_waits_is_kept(db):
    app, owner = db
    with bound(owner) as s:
        add_contact(s, consents=())
    reading = read(f"email,email consent\n{SENDER},yes\n")
    digest = preview(app, reading)
    with bound(owner) as other:
        row = other.scalar(select(Contact).where(Contact.email == SENDER).with_for_update())
        row.opted_out = True
        other.flush()
        result = in_thread(lambda: run(app, reading, digest))
        wait_until_blocked(owner)
        other.commit()
    assert isinstance(result(), service.ImportChanged)
    after = contact(owner)
    assert after.opted_out and after.consents == []


def test_an_opt_out_that_comes_during_the_import_waits_and_wins(db, monkeypatch):
    app, owner = db
    with bound(owner) as s:
        add_contact(s, consents=())
    reading = read(f"email,email consent\n{SENDER},yes\n")
    digest = preview(app, reading)
    real, late = service._write, []

    def opt_out():
        with bound(app) as s:
            s.execute(text("UPDATE contacts SET opted_out = true WHERE email = :e"), {"e": SENDER})
            s.commit()

    def write(*args):
        late.append(in_thread(opt_out))
        wait_until_blocked(owner)
        real(*args)

    monkeypatch.setattr(service, "_write", write)
    run(app, reading, digest)
    assert late[0]() is None
    after = contact(owner)
    assert after.opted_out and after.consents == ["email"]  # the opt-out stops every channel


@pytest.mark.parametrize("round_", range(5))
def test_of_two_imports_at_once_one_writes(db, round_):
    app, owner = db
    first = read("email,name\nana@example.com,Ana\nben@example.com,Ben\n")
    second = read("email,name\nben@example.com,Benjamin\nana@example.com,Anna\n")
    digests = [preview(app, first), preview(app, second)]
    waits = [
        in_thread(lambda r=r, d=d: run(app, r, d)) for r, d in zip((first, second), digests, strict=True)
    ]
    outcomes = [w() for w in waits]
    assert sorted(type(o).__name__ for o in outcomes) == ["ImportChanged", "ImportResult"]
    names = {contact(owner, "ana@example.com").name, contact(owner, "ben@example.com").name}
    assert names in ({"Ana", "Ben"}, {"Anna", "Benjamin"})
    with bound(owner) as s:
        assert len(audit_rows(s, "contact.import")) == 1


def test_imports_of_two_orgs_do_not_wait_for_each_other(db):
    app, owner = db
    reading = read("email,name\nana@example.com,Ana\n")
    digest = preview(app, reading, OTHER_ORG)
    with bound(app) as s:
        service._lock_org(s, ORG)
        assert run(app, reading, digest, OTHER_ORG).counts["new"] == 1
    assert contact(owner, "ana@example.com") is None
    assert contact(owner, "ana@example.com", OTHER_ORG).name == "Ana"


def test_a_contact_created_meanwhile_ends_the_import_without_naming_it(db, monkeypatch):
    app, owner = db
    reading = read("email,name\nana@example.com,Ana\nben@example.com,Ben\n")
    digest = preview(app, reading)
    real = service._write

    def write(*args):
        with bound(owner) as s:
            add_contact(s, email="ben@example.com")
        real(*args)

    monkeypatch.setattr(service, "_write", write)
    with pytest.raises(service.ImportChanged) as changed:
        run(app, reading, digest)
    assert changed.value.__context__ is None and changed.value.__cause__ is None
    assert contact(owner, "ana@example.com") is None and contact(owner, "ben@example.com").name is None


def test_a_violation_does_quote_values_to_a_role_that_row_level_security_does_not_bind(db):
    """Why the import never passes a database error on, `hide_parameters` or not."""
    from sqlalchemy.exc import IntegrityError

    from app.db.session import make_engine

    _, owner = db
    with bound(owner) as s:
        add_contact(s)
    engine = make_engine(address(owner.kw["bind"]))
    with bound(make_sessionmaker(engine)) as s, pytest.raises(IntegrityError) as raw:
        s.add(Contact(org_id=ORG, email=SENDER))
        s.flush()
    engine.dispose()
    assert SENDER in str(raw.value)


def test_a_check_violation_carries_no_value_not_even_in_its_context(db, monkeypatch):
    app, _ = db
    reading = read("email,name\nana@example.com,Ana\n")
    digest = preview(app, reading)
    real = service._write

    def write(session, org_id, changes, ids, now):
        for c in changes:
            object.__setattr__(c.after, "phone", "0912345678")
        real(session, org_id, changes, ids, now)

    monkeypatch.setattr(service, "_write", write)
    with pytest.raises(service.ImportFailed) as failed:
        run(app, reading, digest)
    assert str(failed.value) == "the import failed in the database (23514)"
    assert failed.value.__context__ is None and failed.value.__cause__ is None


@pytest.mark.parametrize(
    ("cells", "reason"), [("no,", "no_consent:email"), (",yes", "opted_out")], ids=["no", "opt-out"]
)
def test_an_import_after_the_claim_is_seen_by_the_second_consent_check(db, monkeypatch, cells, reason):
    app, owner = db
    with bound(owner) as s:
        draft = approved(s)
    reading = read(f"email,email consent,opt out\n{SENDER},{cells}\n")
    digest = preview(app, reading)
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    original = send_layer._still_permitted

    def import_first(session, *args):
        run(app, reading, digest)  # the claim is committed, the provider not yet called
        return original(session, *args)

    monkeypatch.setattr(send_layer, "_still_permitted", import_first)
    with bound(app) as s:
        result = do_send(s, provider, draft)
        assert (result.outcome, result.reason) == ("blocked", reason)
        assert provider.sent == [] and reload(s, draft.id).status == "send_failed"


def test_a_send_waits_for_the_import_and_sees_its_result(db, monkeypatch):
    app, owner = db
    with bound(owner) as s:
        draft = approved(s)
    reading = read(f"email,email consent\n{SENDER},no\n")
    digest = preview(app, reading)
    provider = FakeMailProvider(messages=[], clock=lambda: NOW)
    real, sends = service._write, []

    def send():
        with bound(app) as s:
            return do_send(s, provider, draft)

    def write(*args):
        sends.append(in_thread(send))
        wait_until_blocked(owner)
        real(*args)

    monkeypatch.setattr(service, "_write", write)
    run(app, reading, digest)
    result = sends[0]()
    assert (result.outcome, result.reason) == ("blocked", "no_consent:email")
    assert provider.sent == []


# --- migration 0017


@pytest.mark.real_migrations
def test_0017_needs_no_new_grant_and_its_downgrade_counts_every_org(db):
    from alembic import command

    from tests.test_migrations import _config

    app, owner = db
    reading = read("email,name\nana@example.com,Ana\n")
    run(app, reading, preview(app, reading, OTHER_ORG), OTHER_ORG)
    config = _config(address(owner.kw["bind"]).replace("%", "%%"))
    with pytest.raises(RuntimeError, match="0017: 1 contacts have"):
        command.downgrade(config, "0016")
    forced = text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'contacts'")
    with owner() as s:
        assert s.scalar(forced) is True
        s.execute(text("UPDATE contacts SET name = NULL"))
        s.commit()
    command.downgrade(config, "0016")
    with owner() as s:
        assert s.scalar(forced) is True
    command.upgrade(config, "head")
