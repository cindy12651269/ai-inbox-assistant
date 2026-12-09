"""Pure send-layer rules (ADR 0007)."""

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.sending import (
    claim_is_stale,
    http_status_is_definite_refusal,
    may_resolve_not_sent,
    outbound_message_id,
    reply_subject,
)

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
LEASE = timedelta(minutes=10)


def test_message_id_is_stable_per_draft():
    assert outbound_message_id("abc") == outbound_message_id("abc") == "<draft-abc@ai-inbox.invalid>"
    assert outbound_message_id("abc") != outbound_message_id("abd")


@pytest.mark.parametrize(
    ("subject", "expected"),
    [("Order", "Re: Order"), ("Re: Order", "Re: Order"), ("RE: x", "RE: x"), ("", "Re:")],
)
def test_reply_subject(subject, expected):
    assert reply_subject(subject) == expected


def test_claim_staleness():
    assert not claim_is_stale(None, NOW, LEASE)
    assert not claim_is_stale(NOW - LEASE + timedelta(seconds=1), NOW, LEASE)
    assert claim_is_stale(NOW - LEASE, NOW, LEASE)


def test_resolve_not_sent_needs_an_expired_lease_and_a_miss():
    old = NOW - LEASE - timedelta(seconds=1)
    assert may_resolve_not_sent(old, NOW, LEASE, found=False)
    assert not may_resolve_not_sent(old, NOW, LEASE, found=True)
    assert not may_resolve_not_sent(NOW, NOW, LEASE, found=False)
    assert not may_resolve_not_sent(None, NOW, LEASE, found=False)


@pytest.mark.parametrize(
    ("status", "definite"),
    [
        (400, True),
        (403, True),
        (404, True),
        (429, True),
        (408, False),
        (500, False),
        (503, False),
        (None, False),
        (302, False),
    ],
)
def test_http_status_classification(status, definite):
    assert http_status_is_definite_refusal(status) is definite
