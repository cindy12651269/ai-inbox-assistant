"""The org's usage in one UTC month, and how well the models did on the test set (task 2.4,
ADR 0028). Read only; not mounted in the public demo.

Counts and model names only: no message text, no address, and only rows of the reviewer's org.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from functools import lru_cache
from importlib.resources import files
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.api.deps import ClockDep, ReviewerDep, SessionDep
from app.domain.billing import period_of
from app.domain.eval_summary import EvalNumber
from app.domain.usage import MONTH_PATTERN, month_bounds, split, total
from app.services import billing
from app.services.usage import call_groups

router = APIRouter(prefix="/usage", tags=["usage"])


class TotalsOut(BaseModel):
    calls: int
    failed: int  # an error, or output that could not be used
    tokens: int | None  # null: unknown for every one of the calls
    unknown_token_calls: int
    cost_usd: float | None  # null: unknown for every one of the calls
    unknown_cost_calls: int
    free: bool  # a local or baseline model: no call of it has a cost above 0


class ModelOut(TotalsOut):
    model: str
    kind: str  # "llm" or "embedding"


class DayOut(TotalsOut):
    day: str  # "YYYY-MM-DD", in UTC


class UsageOut(BaseModel):
    month: str  # "YYYY-MM", in UTC
    current_month: str
    messages: int  # counted against the cap in that month
    cap: int  # of the plan the org has now
    totals: TotalsOut
    by_model: list[ModelOut]
    by_day: list[DayOut]  # days with calls only
    evals: list[EvalNumber]


@lru_cache(maxsize=1)
def eval_numbers() -> tuple[EvalNumber, ...]:
    text = files("app.fixtures").joinpath("eval_summary.json").read_text()
    return tuple(EvalNumber.model_validate(n) for n in json.loads(text))


@router.get("", response_model=UsageOut)
def usage(
    session: SessionDep,
    reviewer: ReviewerDep,
    clock: ClockDep,
    month: Annotated[str | None, Query(pattern=MONTH_PATTERN)] = None,
) -> UsageOut:
    current = period_of(clock())
    month = month or current
    start, end = month_bounds(month)
    plan = billing.current_plan(session, reviewer.org_id, start)  # counts that month
    groups = call_groups(session, reviewer.org_id, start, end)
    return UsageOut(
        month=month,
        current_month=current,
        messages=plan.used,
        cap=plan.cap,
        totals=TotalsOut(**asdict(total(groups))),
        by_model=[
            ModelOut(model=model, kind=kind, **asdict(totals))
            for (model, kind), totals in split(groups, lambda g: (g.model, g.kind))
        ],
        by_day=[DayOut(day=day, **asdict(totals)) for day, totals in split(groups, lambda g: g.day)],
        evals=list(eval_numbers()),
    )
