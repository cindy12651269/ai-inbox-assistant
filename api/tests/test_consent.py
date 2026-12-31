from datetime import UTC, datetime, time, timedelta, timezone

import pytest

from app.domain.consent import Channel, Contact, SendPolicy, decide, may_contact
from app.services.contacts import upsert_contact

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


# --- edge cases (task 2.9, ADR 0035) --------------------------------------------------------

NEW_YORK = "America/New_York"


@pytest.mark.parametrize("name", ["", " UTC", "Mars/Olympus", "../etc/passwd", "America", "UTC\0", "a" * 300])
def test_an_unknown_timezone_blocks_and_does_not_crash(name):
    d = decide(contact(timezone=name), Channel.EMAIL, at_taipei(10), [])
    assert (d.allowed, d.reason, d.retry_at) == (False, "invalid_timezone", None)


def test_consent_is_checked_before_the_timezone():
    c = contact(timezone="", opted_out=True)
    assert decide(c, Channel.EMAIL, at_taipei(10), []).reason == "opted_out"


def test_a_send_leaves_the_window_exactly_when_the_retry_time_says():
    now = at_taipei(10)
    sends = [now - timedelta(days=3), now - timedelta(days=1)]
    first = decide(contact(), Channel.EMAIL, now, sends)
    assert not decide(contact(), Channel.EMAIL, first.retry_at - timedelta(microseconds=1), sends).allowed
    assert decide(contact(), Channel.EMAIL, first.retry_at, sends).allowed


def test_the_retry_time_is_right_with_more_sends_than_the_limit():
    now = at_taipei(10)
    sends = [now - timedelta(days=n) for n in (1, 6, 5)]  # in no order, 3 with a limit of 2
    d = decide(contact(), Channel.EMAIL, now, sends)
    assert d.retry_at == now - timedelta(days=5) + timedelta(days=7)
    assert decide(contact(), Channel.EMAIL, d.retry_at, sends).allowed


def test_a_frequency_retry_in_quiet_hours_moves_to_their_end():
    sent = at_taipei(10) - timedelta(days=6, hours=12)  # 22:00 in Taipei
    d = decide(contact(), Channel.EMAIL, at_taipei(10), [sent], SendPolicy(max_sends=1))
    assert d.reason == "frequency_limit"
    assert d.retry_at == at_taipei(8) + timedelta(days=1)
    assert decide(contact(), Channel.EMAIL, d.retry_at, [sent], SendPolicy(max_sends=1)).allowed


@pytest.mark.parametrize(
    ("now", "retry"),
    [
        # Clocks go forward at 02:00 on 2026-03-08: 08:00 is UTC-4 although the night began in UTC-5.
        (datetime(2026, 3, 8, 3, tzinfo=UTC), datetime(2026, 3, 8, 12, tzinfo=UTC)),
        # Clocks go back at 02:00 on 2026-11-01; the second 01:30 is still the same night.
        (datetime(2026, 11, 1, 3, tzinfo=UTC), datetime(2026, 11, 1, 13, tzinfo=UTC)),
        (datetime(2026, 11, 1, 6, 30, tzinfo=UTC), datetime(2026, 11, 1, 13, tzinfo=UTC)),
    ],
)
def test_quiet_hours_end_at_the_local_time_across_a_clock_change(now, retry):
    d = decide(contact(timezone=NEW_YORK), Channel.EMAIL, now, [])
    assert (d.reason, d.retry_at) == ("quiet_hours", retry)
    assert decide(contact(timezone=NEW_YORK), Channel.EMAIL, retry, []).allowed


def test_quiet_hours_that_end_in_the_skipped_hour_still_end():
    policy = SendPolicy(quiet_end=time(2, 30))  # 02:30 does not exist on 2026-03-08 in New York
    c = contact(timezone=NEW_YORK)
    d = decide(c, Channel.EMAIL, datetime(2026, 3, 8, 3, tzinfo=UTC), [], policy)
    assert decide(c, Channel.EMAIL, d.retry_at, [], policy).allowed


def test_consent_alone_ignores_the_clock_and_the_history():
    assert may_contact(contact(timezone=""), Channel.EMAIL).allowed
    assert may_contact(contact(), Channel.VOICE).reason == "no_consent:voice"
    assert may_contact(contact(opted_out=True), Channel.EMAIL).reason == "opted_out"


def test_a_limit_of_no_sends_is_refused():
    with pytest.raises(ValueError):
        SendPolicy(max_sends=0)


def test_a_contact_cannot_be_saved_with_an_unknown_timezone(session):
    with pytest.raises(ValueError, match="time zone"):
        upsert_contact(session, org_id="acme", email="a@example.com", consents=[], timezone="Mars", actor="t")
