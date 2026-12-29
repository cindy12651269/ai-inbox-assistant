"""Keep the eval under the provider's request limit (Groq's free tier: 10 a minute).

Only the eval waits and retries. The product and the demo make each call once (`app.llm`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from app.llm.base import LLMProvider, LLMRateLimited, LLMRequest, LLMResponse

MIN_INTERVAL_S = 7.0  # about 8 requests a minute
DEFAULT_WAIT_S = 60.0  # when the provider names no retry-after
MAX_WAIT_S = 180.0  # longer than this is a daily limit: stop, and continue another day
MAX_REQUESTS = 60  # per run; the account allows 100 a day and the demo needs some


class RequestCapReached(RuntimeError):
    """This run has made all the requests it may."""


class Pacer:
    """Spaces and counts the calls. One is shared by every suite of a run."""

    def __init__(
        self,
        min_interval_s: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_requests: int | None = None,
    ) -> None:
        self.min_interval_s, self.sleep, self._clock = min_interval_s, sleep, clock
        self.max_requests, self.requests = max_requests, 0
        self._last: float | None = None

    def has_room(self, requests: int) -> bool:
        return self.max_requests is None or self.requests + requests <= self.max_requests

    def wait(self) -> None:
        """Called once before every request, a retry included."""
        if not self.has_room(1):
            raise RequestCapReached
        self.requests += 1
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

    @property
    def identity(self) -> Mapping[str, str | None]:
        return self._llm.identity

    def complete(self, request: LLMRequest) -> LLMResponse:
        self._pacer.wait()
        try:
            return self._llm.complete(request)
        except LLMRateLimited as exc:
            wait = retry_after(exc)
            # No room for the retry: stop now, and do not wait for a call that will not be made.
            if wait > MAX_WAIT_S or not self._pacer.has_room(1):
                raise
            self._on_refused(request)  # the refused call is audited too
            print(f"rate limited: waiting {wait:.0f} s")
            self._pacer.sleep(wait)
        self._pacer.wait()
        return self._llm.complete(request)
