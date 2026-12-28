"""Plans and caps (task 2.3, ADR 0027), the pure rules."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.domain.billing import (
    FREE_CAP,
    PRO_CAP,
    can_checkout,
    cap_for,
    checkout_key,
    customer_key,
    has_room,
    period_of,
)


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


@pytest.mark.parametrize("status", [None, "none", "canceled", "incomplete_expired"])
def test_checkout_is_open_without_a_subscription_that_still_exists(status):
    assert can_checkout(status)


@pytest.mark.parametrize("status", ["active", "trialing", "past_due", "incomplete", "unpaid", "paused"])
def test_checkout_is_closed_while_a_subscription_exists(status):
    assert not can_checkout(status)


def test_a_key_is_the_same_for_the_same_state_and_changes_with_each_input():
    made = datetime(2026, 12, 1, tzinfo=UTC)
    state = ("acme", made, None, "price_x", "https://app.test")
    assert checkout_key(*state) == checkout_key(*state)
    other = ("globex", made + timedelta(seconds=1), "cs_1", "price_y", "https://new.test")
    keys = {checkout_key(*state[:n], value, *state[n + 1 :]) for n, value in enumerate(other)}
    assert len(keys | {checkout_key(*state)}) == 6
    assert customer_key("acme", made) != customer_key("acme", made + timedelta(seconds=1))
    assert len(checkout_key("x" * 64, *state[1:])) <= 255  # Stripe's limit
