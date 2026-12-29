"""An org's model usage in one UTC month (task 2.4, ADR 0028). Pure.

An unknown cost or token count stays unknown: it is counted apart and never added as 0.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

# `\d` would also take other scripts' digits.
MONTH_PATTERN = r"^20[0-9]{2}-(0[1-9]|1[0-2])$"


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """The first moment of the month and of the next one, in UTC: [start, end)."""
    year, number = int(month[:4]), int(month[5:])
    start = datetime(year, number, 1, tzinfo=UTC)
    end = datetime(year + number // 12, number % 12 + 1, 1, tzinfo=UTC)
    return start, end


@dataclass(frozen=True)
class Group:
    """The calls of one day, model and kind, as the database adds them up."""

    day: str  # "YYYY-MM-DD", in UTC
    model: str
    kind: str  # "llm" or "embedding"
    calls: int
    failed: int
    tokens: int | None  # the sum of the known ones
    unknown_tokens: int  # calls without a token count
    cost_usd: Decimal | None
    unknown_cost: int
    max_cost_usd: Decimal | None


@dataclass(frozen=True)
class Totals:
    calls: int
    failed: int
    tokens: int | None  # None: calls were made and none reported its tokens
    unknown_token_calls: int
    cost_usd: Decimal | None  # None: calls were made and no cost is known
    unknown_cost_calls: int
    free: bool  # every known cost is exactly 0, and one is known: a local or baseline model


def total(groups: Sequence[Group]) -> Totals:
    calls = sum(g.calls for g in groups)
    unknown_tokens = sum(g.unknown_tokens for g in groups)
    unknown_cost = sum(g.unknown_cost for g in groups)
    costs = [g.max_cost_usd for g in groups if g.max_cost_usd is not None]
    return Totals(
        calls=calls,
        failed=sum(g.failed for g in groups),
        tokens=None if calls and unknown_tokens == calls else sum(g.tokens or 0 for g in groups),
        unknown_token_calls=unknown_tokens,
        cost_usd=(
            None
            if calls and unknown_cost == calls
            else sum((g.cost_usd or Decimal(0) for g in groups), Decimal(0))
        ),
        unknown_cost_calls=unknown_cost,
        free=bool(costs) and max(costs) == 0,
    )


def split[K: Hashable](groups: Sequence[Group], key: Callable[[Group], K]) -> list[tuple[K, Totals]]:
    """Totals per key, in the order of the keys."""
    found: dict[K, list[Group]] = {}
    for group in groups:
        found.setdefault(key(group), []).append(group)
    return [(k, total(found[k])) for k in sorted(found)]
