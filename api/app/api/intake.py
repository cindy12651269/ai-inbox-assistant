"""The web form webhook (task 2.7, ADR 0032). Not mounted in the public demo.

It has no user: the signature is the only thing that lets a request in, checked here as well as in
the gateway, and the org comes from `FORM_ORG_ID`, never from the request. A refusal after a good
signature is logged as a code only."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.body import read_capped
from app.api.deps import ClockDep, SessionDep, SettingsDep
from app.db.models import Org
from app.db.org import bind_org
from app.domain import form
from app.services import intake

log = logging.getLogger(__name__)
router = APIRouter(prefix="/intake", tags=["intake"])


class FormIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=form.ID_PATTERN)  # the sender's id of this submission, signed with it
    email: str = Field(max_length=form.MAX_EMAIL, pattern=form.EMAIL_PATTERN)
    subject: str = Field(default="", max_length=form.MAX_SUBJECT)
    message: str = Field(min_length=1, max_length=form.MAX_MESSAGE, pattern=r"\S")


def _refuse(status: int, code: str, detail: str, headers: dict[str, str] | None = None) -> HTTPException:
    log.warning("form intake refused: %s", code)  # no address and no text
    return HTTPException(status, detail, headers=headers)


def _take(session: Session, org_id: str, data: FormIn, clock) -> intake.Outcome:
    bind_org(session, org_id)
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        # Without its row an org is not metered, so nothing is taken for it.
        raise _refuse(503, "unknown_org", "form intake is not configured")
    return intake.take_submission(
        session,
        org_id=org_id,
        form_id=data.id,
        email=data.email,
        subject=data.subject,
        body=data.message,
        now=clock(),
    )


@router.post("/form")
async def submit_form(
    request: Request, session: SessionDep, settings: SettingsDep, clock: ClockDep
) -> dict[str, str]:
    """200 `stored` or `duplicate`; 400 signature, 409 the id was used for other content, 413, 422,
    429 too many, 503 not set up."""
    if not settings.form_secret:
        raise HTTPException(503, "form intake is not configured")
    body = await read_capped(request, form.MAX_BODY_BYTES)
    signed = form.verified(
        settings.form_secret,
        timestamp=request.headers.get("x-form-timestamp", ""),
        signature=request.headers.get("x-form-signature", ""),
        body=body,
        now_s=int(clock().timestamp()),
    )
    if not signed:
        raise HTTPException(400, "the signature is missing, wrong or too old")
    try:
        data = FormIn.model_validate_json(body)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) if e["loc"] else "body" for e in exc.errors()})
        raise HTTPException(422, f"invalid: {', '.join(fields)[:200]}") from None
    outcome = await run_in_threadpool(_take, session, settings.form_org_id, data, clock)
    if outcome.result == intake.CONFLICT:
        raise _refuse(409, "id_reused", "this id was used for another submission")
    if outcome.result == intake.LIMITED:
        headers = {"Retry-After": str(outcome.retry_after_s)}
        raise _refuse(429, "rate_limited", "too many submissions", headers)
    return {"result": outcome.result}
