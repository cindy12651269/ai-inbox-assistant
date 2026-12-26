"""Wall-clock limits for the tests that guard against slow regexes and parsers.

One sample can be slowed by something that is not the code, such as a pause on a shared CI runner.
Code that is really slow is slow every time, so the fastest of a few runs is what a limit is for.
"""

from __future__ import annotations

import time
from collections.abc import Callable

RUNS = 3


def fastest(
    run: Callable[[], object],
    limit: float,
    *,
    before: Callable[[], object] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> float:
    """The shortest time of up to RUNS calls of `run`, in seconds; it stops at the first one under
    `limit`. `before` is called ahead of each one and is not timed."""
    best = float("inf")
    for _ in range(RUNS):
        if before is not None:
            before()
        started = clock()
        run()
        best = min(best, clock() - started)
        if best < limit:
            break
    return best
