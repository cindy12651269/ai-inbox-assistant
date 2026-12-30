from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import String, func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.db.models import AuditLog, Document, Message
from app.domain.mail import InboundMessage
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import SEED_EMAILS
from app.services.ingest import (
    _ID_FIELDS,
    _OPTIONAL_ID_FIELDS,
    _TEXT_FIELDS,
    REJECTED_ID_MAX,
    column_limit,
    fetch_and_store,
)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
N = len(SEED_EMAILS)


def _count(session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


def _audits(session) -> list[AuditLog]:
    return list(session.scalars(select(AuditLog).order_by(AuditLog.created_at)))


def test_stores_all_new_messages(session, fake_provider):
    result = fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)

    assert (result.fetched, result.stored, result.duplicates) == (N, N, 0)
    assert _count(session, Message) == N
    row = session.scalars(select(Message).where(Message.provider_id == "fake-001")).one()
    assert row.org_id == "demo" and row.provider == "fake" and row.source == "email"
    assert row.sender == "maria.lopez@example.com"  # stored as-is; masking applies to logs/audit
    assert row.received_at.replace(tzinfo=UTC) == datetime(2026, 11, 2, 9, tzinfo=UTC)


def test_second_fetch_dedups(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    result = fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)

    assert (result.fetched, result.stored, result.duplicates) == (N, 0, N)
    assert result.message_ids == ()
    assert _count(session, Message) == N


def test_duplicate_within_one_batch_stored_once(session):
    m = SEED_EMAILS[0].message
    result = fetch_and_store(session, FakeMailProvider([m, m]), org_id="demo", since=EPOCH)
    assert (result.fetched, result.stored, result.duplicates) == (2, 1, 1)


def test_same_provider_id_in_other_org_is_stored(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="org-a", since=EPOCH)
    result = fetch_and_store(session, fake_provider, org_id="org-b", since=EPOCH)
    assert result.stored == N
    assert _count(session, Message) == 2 * N


def test_same_provider_id_from_other_provider_is_stored(session):
    m = SEED_EMAILS[0].message

    class OtherProvider(FakeMailProvider):
        name = "outlook"
        mailbox = "outlook:0123456789abcdef"

    fetch_and_store(session, FakeMailProvider([m]), org_id="demo", since=EPOCH)
    assert fetch_and_store(session, OtherProvider([m]), org_id="demo", since=EPOCH).stored == 1


def test_every_fetch_writes_one_audit_row(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    fetch_and_store(session, FakeMailProvider([]), org_id="demo", since=EPOCH)

    audits = _audits(session)
    assert [a.action for a in audits] == ["mail.fetch"] * 3
    first, second, empty = (a.payload for a in audits)
    assert (first["fetched"], first["stored"], first["duplicates"]) == (N, N, 0)
    assert len(first["message_ids"]) == N
    assert (second["stored"], second["duplicates"]) == (0, N)
    assert empty["fetched"] == 0
    assert audits[0].entity == "provider:fake"
    assert audits[0].latency_ms is not None


def test_audit_payload_has_no_message_content(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    blob = str(_audits(session)[0].payload)
    for s in SEED_EMAILS:
        assert s.message.sender not in blob
        assert s.message.subject not in blob


def test_audit_actor_masked_but_internal_refs_kept(session):
    org = "a1b2c3d4-1234-4567-8901-abcdef012345"  # a UUID that the PII masker would mangle
    fetch_and_store(session, FakeMailProvider([]), org_id=org, since=EPOCH, actor="ops@example.com")
    audit = _audits(session)[0]
    assert audit.actor == "o***@example.com"
    assert audit.payload["org_id"] == org


def test_audit_message_ids_equal_stored_row_ids(session, fake_provider):
    fetch_and_store(session, fake_provider, org_id="demo", since=EPOCH)
    stored_ids = {str(i) for i in session.scalars(select(Message.id))}
    assert len(stored_ids) == N
    assert set(_audits(session)[0].payload["message_ids"]) == stored_ids


def test_provider_failure_writes_failed_audit_and_reraises(session):
    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise ConnectionError("gmail unreachable for jane.doe@example.com")

    with pytest.raises(ConnectionError):
        fetch_and_store(session, Broken(), org_id="demo", since=EPOCH)

    audits = _audits(session)
    assert [a.action for a in audits] == ["mail.fetch_failed"]
    assert audits[0].payload["error"] == "ConnectionError"
    assert audits[0].payload["stage"] == "fetch"
    assert "jane.doe" not in str(audits[0].payload)
    assert _count(session, Message) == 0


def test_audit_persists_across_sessions(engine, fake_provider):
    from tests.conftest import new_session

    with new_session(engine) as s1:
        fetch_and_store(s1, fake_provider, org_id="demo", since=EPOCH)
    with new_session(engine) as s2:
        assert _count(s2, AuditLog) == 1
        assert _count(s2, Message) == N


def test_naive_received_at_is_treated_as_utc(session):
    m = InboundMessage(
        provider_id="naive-1",
        thread_id="t",
        sender="a@example.com",
        subject="s",
        body="b",
        received_at=datetime(2026, 11, 20, 8, 0),
    )
    fetch_and_store(session, FakeMailProvider([m]), org_id="demo", since=EPOCH)
    row = session.scalars(select(Message)).one()
    assert row.received_at.replace(tzinfo=UTC) == datetime(2026, 11, 20, 8, 0, tzinfo=UTC)


# --- storage failures ------------------------------------------------------------------------


def test_storage_constraint_error_is_audited_not_counted_as_duplicate(session, monkeypatch):
    # An IntegrityError whose row does not exist afterwards (e.g. a CHECK or NOT NULL violation),
    # raised by the first message insert only, so the failure audit row can still be committed.
    real_flush = session.flush
    calls = {"n": 0}

    def violating_flush(*args, **kwargs):
        if calls["n"] == 0 and any(isinstance(row, Message) for row in session.new):
            calls["n"] = 1
            raise IntegrityError("INSERT", {}, Exception("check constraint failed"))
        return real_flush(*args, **kwargs)

    monkeypatch.setattr(session, "flush", violating_flush)
    with pytest.raises(IntegrityError):
        fetch_and_store(session, FakeMailProvider(), org_id="demo", since=EPOCH)
    monkeypatch.undo()

    audits = _audits(session)
    assert [a.action for a in audits] == ["mail.fetch_failed"]
    assert audits[0].payload["stage"] == "store"
    assert audits[0].payload["error"] == "IntegrityError"
    assert _count(session, Message) == 0


def test_storage_database_error_is_audited_and_batch_rolled_back(session, monkeypatch):
    real_flush = session.flush
    calls = {"n": 0}

    def flaky_flush(*args, **kwargs):
        calls["n"] += any(isinstance(row, Message) for row in session.new)
        if calls["n"] == 3:  # the third message insert: two messages are already in
            calls["n"] += 1  # only once, so the failure audit row can be written
            raise OperationalError("INSERT", {}, Exception("disk full"))
        return real_flush(*args, **kwargs)

    monkeypatch.setattr(session, "flush", flaky_flush)
    with pytest.raises(OperationalError):
        fetch_and_store(session, FakeMailProvider(), org_id="demo", since=EPOCH)
    monkeypatch.undo()

    audits = _audits(session)
    assert [a.action for a in audits] == ["mail.fetch_failed"]
    assert audits[0].payload["stage"] == "store"
    assert _count(session, Message) == 0
    assert _count(session, Document) == 0


# --- column limits and NUL ---------------------------------------------------------------------


def _string_columns_fed_from_inbound() -> set[str]:
    inbound_fields = set(InboundMessage.__dataclass_fields__)
    return {
        c.name
        for c in Message.__table__.columns
        if isinstance(c.type, String) and c.type.length and c.name in inbound_fields
    }


def test_every_limited_column_is_either_truncated_or_validated():
    # A new String(n) column copied from InboundMessage must be handled, or Postgres rejects long values.
    assert _string_columns_fed_from_inbound() == set(_TEXT_FIELDS) | set(_ID_FIELDS) | set(
        _OPTIONAL_ID_FIELDS
    )


def test_oversized_text_is_truncated_to_model_limits_and_nul_stripped(session):
    fields = {f: "x\x00" * (column_limit(f) + 50) for f in _TEXT_FIELDS}
    m = InboundMessage(
        provider_id="big-1",
        thread_id="t-big",
        body="hello\x00world" * 1000,
        received_at=datetime(2026, 11, 20, tzinfo=UTC),
        **fields,
    )
    result = fetch_and_store(session, FakeMailProvider([m]), org_id="demo", since=EPOCH)
    assert result.stored == 1

    row = session.scalars(select(Message)).one()
    for f in _TEXT_FIELDS:
        value = getattr(row, f)
        assert len(value) == column_limit(f), f  # SQLite would accept longer: check against the model
        assert "\x00" not in value
    assert "\x00" not in row.body
    assert row.body.startswith("helloworld")


@pytest.mark.parametrize("field", _ID_FIELDS)
def test_oversized_or_nul_ids_are_rejected_not_truncated(session, field):
    good = SEED_EMAILS[0].message
    too_long = replace(good, **{field: "i" * (column_limit(field) + 1)})
    with_nul = replace(SEED_EMAILS[1].message, **{field: "id\x00x"})

    provider = FakeMailProvider([too_long, with_nul, SEED_EMAILS[2].message])
    result = fetch_and_store(session, provider, org_id="demo", since=EPOCH)

    assert (result.fetched, result.stored, result.duplicates, result.rejected) == (3, 1, 0, 2)
    payload = _audits(session)[0].payload
    assert payload["rejected"] == 2
    assert payload["rejected_provider_ids"] == list(result.rejected_provider_ids)
    assert len(payload["rejected_provider_ids"]) == 2


def test_rejected_provider_ids_are_truncated_masked_and_nul_free(session):
    base = SEED_EMAILS[0].message
    long_id = replace(base, provider_id="a" * 300)
    pii_id = replace(base, provider_id="call 4155550134 " + "z" * 300)

    result = fetch_and_store(session, FakeMailProvider([long_id, pii_id]), org_id="demo", since=EPOCH)

    refs = _audits(session)[0].payload["rejected_provider_ids"]
    assert refs == list(result.rejected_provider_ids)
    assert refs[0] == "a" * REJECTED_ID_MAX
    assert all(len(r) <= REJECTED_ID_MAX and "\x00" not in r for r in refs)
    assert "4155550134" not in refs[1]


# --- org_id validation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "org_id",
    [None, "", "Demo", "jane.doe@example.com", "has space", "-lead", "12345678", "x" * 65, "org/1"],
)
def test_invalid_org_id_is_rejected_before_any_write(session, fake_provider, org_id):
    with pytest.raises(ValueError, match="org_id"):
        fetch_and_store(session, fake_provider, org_id=org_id, since=EPOCH)
    assert _count(session, Message) == 0
    assert _count(session, AuditLog) == 0


@pytest.mark.parametrize("org_id", ["demo", "acme-plumbing", "org_2", "12345678-abcd-4def-8abc-def012345678"])
def test_valid_org_ids_are_accepted(session, org_id):
    assert fetch_and_store(session, FakeMailProvider([]), org_id=org_id, since=EPOCH).fetched == 0


# --- realistic `since` (now - 7 days, with microseconds), as the fetch CLI passes it ----------


def _since_last_week() -> datetime:
    since = datetime.now(UTC) - timedelta(days=7)
    assert since.microsecond  # the case that used to trip the PII guard
    return since


def test_fetch_with_microsecond_since_succeeds_and_audits(session):
    since = _since_last_week()
    recent = replace(SEED_EMAILS[0].message, received_at=datetime.now(UTC) - timedelta(days=1))

    result = fetch_and_store(session, FakeMailProvider([recent]), org_id="demo", since=since)

    assert result.stored == 1
    audit = _audits(session)[0]
    assert audit.action == "mail.fetch"
    assert audit.payload["since"] == since.isoformat(timespec="seconds")
    assert audit.payload["message_ids"] == [str(session.scalars(select(Message.id)).one())]


def test_provider_failure_with_microsecond_since_is_audited(session):
    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise TimeoutError("gmail timed out")

    since = _since_last_week()
    with pytest.raises(TimeoutError):
        fetch_and_store(session, Broken(), org_id="demo", since=since)

    audit = _audits(session)[0]
    assert audit.action == "mail.fetch_failed"
    assert audit.payload["since"] == since.isoformat(timespec="seconds")
    assert audit.payload["error"] == "TimeoutError"


def test_failed_audit_write_reraises_original_error_with_audit_error_attached(session, monkeypatch):
    import app.services.ingest as ingest

    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise ConnectionError("provider down")

    def failing_record(*args, **kwargs):
        raise RuntimeError("audit table unavailable")

    monkeypatch.setattr(ingest, "record", failing_record)
    with pytest.raises(ConnectionError) as info:
        fetch_and_store(session, Broken(), org_id="demo", since=EPOCH)

    assert isinstance(info.value.__cause__, RuntimeError)
    assert any("RuntimeError" in note for note in info.value.__notes__)
    assert _count(session, AuditLog) == 0


def test_failing_rollback_reraises_original_error_with_rollback_error_attached(session, monkeypatch):
    import app.services.ingest as ingest

    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise ConnectionError("provider down")

    def failing_rollback():
        raise OperationalError("ROLLBACK", {}, Exception("connection lost"))

    recorded = []
    monkeypatch.setattr(ingest, "record", lambda *a, **k: recorded.append(k))
    monkeypatch.setattr(session, "rollback", failing_rollback)
    with pytest.raises(ConnectionError) as info:
        fetch_and_store(session, Broken(), org_id="demo", since=EPOCH)

    assert isinstance(info.value.__cause__, OperationalError)
    assert any(n.startswith("rollback") and "OperationalError" in n for n in info.value.__notes__)
    assert recorded == []  # no audit write on a session whose rollback failed


def test_failed_audit_write_and_failing_rollback_keep_original_error(session, monkeypatch):
    import app.services.ingest as ingest

    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise ConnectionError("provider down")

    calls = {"rollback": 0}
    real_rollback = session.rollback

    def rollback_fails_second_time():
        calls["rollback"] += 1
        if calls["rollback"] > 1:
            raise OperationalError("ROLLBACK", {}, Exception("connection lost"))
        real_rollback()

    def failing_record(*args, **kwargs):
        raise RuntimeError("audit table unavailable")

    monkeypatch.setattr(ingest, "record", failing_record)
    monkeypatch.setattr(session, "rollback", rollback_fails_second_time)
    with pytest.raises(ConnectionError) as info:
        fetch_and_store(session, Broken(), org_id="demo", since=EPOCH)

    assert isinstance(info.value.__cause__, RuntimeError)
    notes = info.value.__notes__
    assert any("audit write" in n and "RuntimeError" in n for n in notes)
    assert any("rollback" in n and "OperationalError" in n for n in notes)
    assert calls["rollback"] == 2
