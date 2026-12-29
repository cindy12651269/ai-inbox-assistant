"""What the background worker does after a model call fails (task 2.5, ADR 0029). Pure.

Every failure pauses the model calls with a capped exponential backoff. The open question is
whether the message or the provider is at fault. An error that no message can cause (cannot
connect, rate limit) blames nobody. Any other error makes the message a suspect, and it gets a
strike only if the very next attempt, on another message, succeeds. So failures during an outage
never add up, and a message that fails while others succeed goes to a human after MAX_STRIKES.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field

BACKOFF_FIRST_S = 5.0
BACKOFF_CAP_S = 300.0
RETRY_AFTER_CAP_S = 3600.0  # a provider asking for more is asked again after an hour
MAX_STRIKES = 3


def backoff_delay(failures: int, retry_after_s: float | None = None) -> float:
    """The pause after the `failures`th failure in a row. The provider's Retry-After lengthens it
    but never shortens it."""
    delay = min(BACKOFF_FIRST_S * 2 ** min(max(failures - 1, 0), 16), BACKOFF_CAP_S)
    return max(delay, min(retry_after_s or 0.0, RETRY_AFTER_CAP_S))


@dataclass
class QueueHealth:
    """One worker's memory of recent failures. It is not stored: a restart forgets the strikes."""

    failures: int = 0  # in a row
    _suspect: Hashable | None = None
    _provider_wide: bool = False  # the last failure was one no message can cause
    _failed: Counter = field(default_factory=Counter)  # per message still waiting
    _strikes: Counter = field(default_factory=Counter)

    @property
    def outage(self) -> bool:
        """Sure enough to say so: the provider said it, or two attempts failed in a row."""
        return self.failures >= 2 or (self.failures == 1 and self._provider_wide)

    def choose[T: Hashable](self, waiting: Sequence[T]) -> T:
        """The message to try next, out of `waiting` (oldest first, not empty). The oldest, unless
        the last failure may have been its own fault: then the one that failed least."""
        if not self.failures or self._provider_wide:
            return waiting[0]
        return min(waiting, key=lambda item: self._failed[item])

    def failed(self, item: Hashable, *, provider_wide: bool) -> None:
        self.failures += 1
        self._provider_wide = provider_wide
        self._failed[item] += 1
        first = self.failures == 1 and not provider_wide
        self._suspect = item if first else None

    def succeeded[T: Hashable](self, item: T) -> tuple[T, int] | None:
        """The model answered for `item`. Returns (message, strikes) for a message that now has
        MAX_STRIKES and should go to a human."""
        suspect, self._suspect = self._suspect, None
        self.failures = 0
        self._failed.pop(item, None)
        self._strikes.pop(item, None)
        if suspect is None or suspect == item:
            return None
        self._strikes[suspect] += 1
        if self._strikes[suspect] < MAX_STRIKES:
            return None
        self._failed.pop(suspect, None)
        return suspect, self._strikes.pop(suspect)
