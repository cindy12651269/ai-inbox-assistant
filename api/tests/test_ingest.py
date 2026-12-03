from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.db.models import AuditLog, Message
from app.domain.mail import InboundMessage
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import SEED_EMAILS
from app.services.ingest import fetch_and_store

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


def test_audit_actor_and_payload_are_masked(session):
    class Leaky(FakeMailProvider):
        name = "fake"

    fetch_and_store(session, Leaky([]), org_id="owner@example.com", since=EPOCH, actor="ops@example.com")
    audit = _audits(session)[0]
    assert audit.actor == "o***@example.com"
    assert audit.payload["org_id"] == "o***@example.com"


def test_provider_failure_writes_failed_audit_and_reraises(session):
    class Broken(FakeMailProvider):
        def fetch_new(self, since):
            raise ConnectionError("gmail unreachable for jane.doe@example.com")

    with pytest.raises(ConnectionError):
        fetch_and_store(session, Broken(), org_id="demo", since=EPOCH)

    audits = _audits(session)
    assert [a.action for a in audits] == ["mail.fetch_failed"]
    assert audits[0].payload["error"] == "ConnectionError"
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
