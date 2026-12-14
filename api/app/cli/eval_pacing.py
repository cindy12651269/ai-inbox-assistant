"""Keep the eval under the provider's request limit (Groq's free tier: 10 a minute).

Only the eval waits and retries. The product and the demo make each call once (`app.llm`).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from app.llm.base import LLMProvider, LLMRateLimited, LLMRequest, LLMResponse

MIN_INTERVAL_S = 7.0  # about 8 requests a minute
DEFAULT_WAIT_S = 60.0  # when the provider names no retry-after
MAX_WAIT_S = 180.0  # longer than this is a daily limit: stop, and continue another day


class Pacer:
    """Spaces the starts of calls. One is shared by every suite of a run."""

    def __init__(
        self,
        min_interval_s: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.min_interval_s, self.sleep, self._clock = min_interval_s, sleep, clock
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None and (left := self._last + self.min_interval_s - self._clock()) > 0:
            self.sleep(left)
        self._last = self._clock()


def retry_after(exc: LLMRateLimited) -> float:
    """The seconds the provider asked for, from the response behind the error."""
    response = getattr(exc.__cause__, "response", None)
    try:
        return max(float(response.headers["retry-after"]), 0.0)
    except (AttributeError, KeyError, TypeError, ValueError):
        return DEFAULT_WAIT_S


class PacedLLM:
    """An `LLMProvider` that waits its turn, and after a refusal waits once and calls again."""

    def __init__(self, llm: LLMProvider, pacer: Pacer, on_refused: Callable[[LLMRequest], None]) -> None:
        self.model, self.is_baseline = llm.model, llm.is_baseline
        self._llm, self._pacer, self._on_refused = llm, pacer, on_refused

    def complete(self, request: LLMRequest) -> LLMResponse:
        self._pacer.wait()
        try:
            return self._llm.complete(request)
        except LLMRateLimited as exc:
            wait = retry_after(exc)
            if wait > MAX_WAIT_S:
                raise
            self._on_refused(request)  # the refused call is audited too
            print(f"rate limited: waiting {wait:.0f} s")
            self._pacer.sleep(wait)
        self._pacer.wait()
        return self._llm.complete(request)
