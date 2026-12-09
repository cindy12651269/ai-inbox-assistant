from datetime import UTC, datetime

from app.domain.mail import OutboundMessage
from app.mail.fake import FakeMailProvider
from app.mail.fixtures import CATEGORIES, SEED_EMAILS


def test_seed_covers_every_category():
    by_cat = {c: [s for s in SEED_EMAILS if s.category == c] for c in CATEGORIES}
    assert all(len(v) >= 3 for v in by_cat.values())
    assert len({s.message.provider_id for s in SEED_EMAILS}) == len(SEED_EMAILS)


def test_seed_is_synthetic():
    for s in SEED_EMAILS:
        domain = s.message.sender.rsplit("@", 1)[1]
        assert domain.startswith("example.") or ".example." in domain


def test_fetch_new_filters_by_since_and_sorts():
    p = FakeMailProvider()
    all_msgs = p.fetch_new(datetime(1970, 1, 1, tzinfo=UTC))
    assert len(all_msgs) == len(SEED_EMAILS)
    assert [m.received_at for m in all_msgs] == sorted(m.received_at for m in all_msgs)

    cutoff = datetime(2026, 11, 10, 12, tzinfo=UTC)
    later = p.fetch_new(cutoff)
    assert later and all(m.received_at > cutoff for m in later)
    assert len(later) < len(all_msgs)


def test_fetch_new_accepts_naive_since():
    assert FakeMailProvider().fetch_new(datetime(2026, 11, 16))


def test_send_records_without_network():
    p = FakeMailProvider(messages=[])
    msg_id = p.send(OutboundMessage(to="x@example.com", subject="Hi", body="Hello"))
    assert msg_id == "fake-sent-1"
    assert p.sent[0].to == "x@example.com"


def test_failure_modes_and_search_lag():
    from datetime import UTC, timedelta

    import pytest

    from app.domain.mail import SendRejected
    from app.mail.fake import SimulatedCrash

    now = [datetime(2026, 12, 9, 10, 0, tzinfo=UTC)]
    p = FakeMailProvider(messages=[], clock=lambda: now[0], search_lag=timedelta(minutes=5))
    out = OutboundMessage(to="x@example.com", subject="Hi", body="Hello", message_id="<m1@x>")

    p.fail_next = "rejected"
    with pytest.raises(SendRejected):
        p.send(out)
    p.fail_next = "timeout_not_sent"
    with pytest.raises(TimeoutError):
        p.send(out)
    assert p.sent == []

    p.fail_next = "crash_after_send"
    with pytest.raises(SimulatedCrash):
        p.send(out)
    assert len(p.sent) == 1 and not isinstance(SimulatedCrash(), Exception)
    assert p.find_sent("<m1@x>") is None  # not indexed yet
    now[0] += timedelta(minutes=5)
    assert p.find_sent("<m1@x>") == "fake-sent-1"
    assert p.find_sent("<other@x>") is None
