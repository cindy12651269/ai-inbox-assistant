"""Saved eval results: what is finished, and how many tokens were spent (ADR 0016). Pure."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict


class _Saved(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Call(_Saved):
    step: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


class Result(_Saved):
    """One case run by one backend. `output` is None only when the reply was unusable."""

    backend: str
    case_id: str
    fingerprint: str  # of everything that could change the answer
    at: datetime
    commit: str
    output: dict[str, Any] | None
    calls: tuple[Call, ...] = ()
    error: str | None = None


class Spend(_Saved):
    """One call to a rate-limited provider. Kept apart from results: an unfinished case and a
    replaced result cost tokens too."""

    at: datetime
    tokens: int


def fingerprint(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def is_finished(results: Sequence[Result], backend: str, case_id: str, mark: str) -> bool:
    return any(r.backend == backend and r.case_id == case_id and r.fingerprint == mark for r in results)


def upsert(results: Sequence[Result], new: Result) -> list[Result]:
    """One result per backend and case: a newer one replaces the older."""
    kept = [r for r in results if (r.backend, r.case_id) != (new.backend, new.case_id)]
    return sorted([*kept, new], key=lambda r: (r.backend, r.case_id))


def spent_last_day(spend: Sequence[Spend], now: datetime) -> int:
    return sum(s.tokens for s in spend if s.at > now - timedelta(days=1))


def within_budget(spend: Sequence[Spend], now: datetime, *, budget: int, reserve: int) -> bool:
    """Whether one more case, assumed to cost `reserve` tokens, fits in the last 24 hours."""
    return spent_last_day(spend, now) + reserve <= budget
