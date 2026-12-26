"""Plans and caps (task 2.3, ADR 0027), the pure rules."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.domain.billing import FREE_CAP, PRO_CAP, cap_for, has_room, period_of


@pytest.mark.parametrize("status", ["active", "trialing", "past_due"])
def test_a_paying_status_gets_the_pro_cap(status):
    assert cap_for(status) == PRO_CAP == 1000


@pytest.mark.parametrize(
    "status", [None, "none", "incomplete", "incomplete_expired", "canceled", "unpaid", "paused"]
)
def test_anything_else_gets_the_free_cap(status):
    assert cap_for(status) == FREE_CAP == 50


def test_there_is_room_below_the_cap_only():
    assert has_room(49, 50) and not has_room(50, 50) and not has_room(51, 50)


def test_the_month_is_the_utc_one():
    assert period_of(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == "2026-12"
    ahead = timezone(timedelta(hours=8))
    assert period_of(datetime(2027, 1, 1, 7, 59, tzinfo=ahead)) == "2026-12"
