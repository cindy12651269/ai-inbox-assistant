from datetime import UTC, datetime, time, timedelta, timezone

import pytest

from app.domain.consent import Channel, Contact, SendPolicy, decide

TAIPEI = "Asia/Taipei"


def contact(**kw) -> Contact:
    base = dict(id="c1", timezone=TAIPEI, consents=frozenset({Channel.EMAIL, Channel.SMS}))
    base.update(kw)
    return Contact(**base)


def at_taipei(hour: int, minute: int = 0) -> datetime:
    # Taipei is UTC+8 with no daylight saving.
    return datetime(2026, 12, 3, hour, minute, tzinfo=UTC) - timedelta(hours=8)


def test_allowed_in_daytime_with_consent():
    d = decide(contact(), Channel.SMS, at_taipei(10), [])
    assert d.allowed and d.reason == "ok"


def test_opt_out_blocks_every_channel():
    c = contact(opted_out=True)
    for ch in Channel:
        assert decide(c, ch, at_taipei(10), []).reason == "opted_out"


def test_missing_channel_consent_blocks():
    d = decide(contact(), Channel.WHATSAPP, at_taipei(10), [])
    assert not d.allowed and d.reason == "no_consent:whatsapp"


@pytest.mark.parametrize("hour", [21, 23, 0, 7])
def test_quiet_hours_across_midnight(hour):
    now = at_taipei(hour)
    d = decide(contact(), Channel.SMS, now, [])
    assert not d.allowed and d.reason == "quiet_hours"
    local_retry = d.retry_at.astimezone(timezone(timedelta(hours=8)))
    assert local_retry.time() == time(8, 0)
    assert d.retry_at > now


def test_boundary_8am_is_allowed():
    assert decide(contact(), Channel.SMS, at_taipei(8), []).allowed


def test_frequency_limit():
    now = at_taipei(10)
    sends = [now - timedelta(days=1), now - timedelta(days=3)]
    d = decide(contact(), Channel.EMAIL, now, sends)
    assert not d.allowed and d.reason == "frequency_limit"
    assert d.retry_at == now - timedelta(days=3) + timedelta(days=7)


def test_old_sends_outside_window_do_not_count():
    now = at_taipei(10)
    sends = [now - timedelta(days=8), now - timedelta(days=9)]
    assert decide(contact(), Channel.EMAIL, now, sends).allowed


def test_quiet_hours_disabled_when_start_equals_end():
    policy = SendPolicy(quiet_start=time(0, 0), quiet_end=time(0, 0))
    assert decide(contact(), Channel.SMS, at_taipei(3), [], policy).allowed


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        decide(contact(), Channel.SMS, datetime(2026, 12, 3, 10), [])
