"""The background worker's pure rules (task 2.5, ADR 0029) and the errors it reads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from openai import APIConnectionError, APITimeoutError

from app.domain.queue import BACKOFF_CAP_S, MAX_STRIKES, RETRY_AFTER_CAP_S, QueueHealth, backoff_delay
from app.llm.base import LLMRateLimited
from app.llm.transient import is_provider_wide, retry_after_s

REQUEST = httpx.Request("POST", "http://model.invalid/api/chat")


def _status(code: int, **headers) -> httpx.HTTPStatusError:
    response = httpx.Response(code, headers=headers, request=REQUEST)
    return httpx.HTTPStatusError("x", request=REQUEST, response=response)


def test_backoff_grows_and_is_capped():
    assert [backoff_delay(n) for n in (1, 2, 3, 4)] == [5, 10, 20, 40]
    assert backoff_delay(20) == backoff_delay(10_000) == BACKOFF_CAP_S


def test_retry_after_lengthens_the_pause_but_never_shortens_it():
    assert backoff_delay(1, 120) == 120
    assert backoff_delay(4, 1) == 40
    assert backoff_delay(1, 10**9) == RETRY_AFTER_CAP_S


@pytest.mark.parametrize(
    ("error", "wide"),
    [
        (LLMRateLimited("x"), True),
        (httpx.ConnectError("x"), True),
        (httpx.ConnectTimeout("x"), True),
        (APIConnectionError(request=REQUEST), True),
        (_status(429), True),
        (_status(503), True),
        (APITimeoutError(request=REQUEST), False),
        (httpx.ReadTimeout("x"), False),
        (_status(500), False),
        (ValueError("x"), False),
    ],
)
def test_which_errors_no_message_can_cause(error, wide):
    assert is_provider_wide(error) is wide


def test_retry_after_is_read_from_the_error_or_its_cause():
    assert retry_after_s(_status(429, **{"retry-after": "30"})) == 30
    wrapped = LLMRateLimited("x")
    wrapped.__cause__ = _status(429, **{"retry-after": "7"})
    assert retry_after_s(wrapped) == 7
    date = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    assert 60 < retry_after_s(_status(503, **{"retry-after": date})) <= 90
    for none in (_status(429), _status(429, **{"retry-after": "soon"}), LLMRateLimited("x")):
        assert retry_after_s(none) is None


def test_failures_during_an_outage_never_strike():
    health = QueueHealth()
    for _ in range(20):
        health.failed("a", provider_wide=False)
        health.failed("b", provider_wide=False)
        assert health.succeeded("c") is None
    assert health._strikes == {}


def test_a_message_that_fails_while_others_succeed_strikes_out():
    health = QueueHealth()
    given_up = []
    for n in range(MAX_STRIKES):
        health.failed("bad", provider_wide=False)
        assert health.choose(["bad", f"ok-{n}"]) == f"ok-{n}"  # not the one that just failed
        given_up.append(health.succeeded(f"ok-{n}"))
    assert given_up == [None] * (MAX_STRIKES - 1) + [("bad", MAX_STRIKES)]


def test_a_provider_wide_error_blames_nobody_and_keeps_the_order():
    health = QueueHealth()
    for n in range(MAX_STRIKES + 2):
        health.failed("a", provider_wide=True)
        assert health.outage and health.choose(["a", "b"]) == "a"
        assert health.succeeded(f"ok-{n}") is None
