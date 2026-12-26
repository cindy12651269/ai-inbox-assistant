"""The helper of the wall-clock limit tests, with a clock the test moves itself."""

from __future__ import annotations

import pytest

from tests.timing import fastest


def _timed(durations: list[float], **kwargs) -> tuple[float, int]:
    """(what `fastest` returns, how many runs it made) for runs that take `durations`."""
    now, left = [0.0], list(durations)

    def run() -> None:
        now[0] += left.pop(0)

    best = fastest(run, 0.2, clock=lambda: now[0], **kwargs)
    return best, len(durations) - len(left)


def test_one_slow_run_followed_by_a_fast_one_passes():
    assert _timed([0.5, 0.01, 0.5]) == (pytest.approx(0.01), 2)


def test_three_slow_runs_fail():
    best, runs = _timed([0.5, 0.3, 0.4, 0.01])
    assert best >= 0.2 and runs == 3


def test_a_fast_first_run_is_the_only_one():
    assert _timed([0.01, 0.5]) == (pytest.approx(0.01), 1)


def test_what_comes_before_each_run_is_not_timed():
    calls = []
    best, runs = _timed([0.5, 0.01], before=lambda: calls.append("before"))
    assert calls == ["before", "before"] and runs == 2 and best < 0.2
