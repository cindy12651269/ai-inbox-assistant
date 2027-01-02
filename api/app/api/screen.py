"""A task proposed from a picture of the screen (task 5.2, ADR 0044), for the Chrome extension.

Nothing is stored or created here: the person checks the proposal and adds it with `POST /tasks`. The
picture is the raw request body, so nothing of it is read before the caller is known. Not mounted in
the public demo.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.api.body import read_capped
from app.api.deps import ReviewerDep, ScreenReaderDep, SessionDep
from app.domain.ocr import DocumentUnreadable, OcrUnavailable, Unreadable
from app.domain.screen import MAX_SCREEN_BYTES, ScreenRefused, check_screen
from app.domain.triage import UrgencyLevel
from app.services import screen

router = APIRouter(prefix="/screen-summary", tags=["screen"])


class ReadByOut(BaseModel):
    kind: Literal["own", "outside"]
    name: str | None


class ReaderOut(BaseModel):
    read_by: ReadByOut | None  # None: no vision model is configured


class ProposalOut(BaseModel):
    title: str
    urgency: UrgencyLevel


@router.get("", response_model=ReaderOut)
def who_reads(reviewer: ReviewerDep, reader: ScreenReaderDep) -> ReaderOut:
    """Who would see a picture, for the person to know before it leaves the browser."""
    if reader is None:
        return ReaderOut(read_by=None)
    return ReaderOut(read_by=ReadByOut(kind=reader.read_by.kind, name=reader.read_by.name))


@router.post("", response_model=ProposalOut)
async def propose(
    request: Request, session: SessionDep, reviewer: ReviewerDep, reader: ScreenReaderDep
) -> ProposalOut:
    """One model call for one PNG.

    413 too many bytes, 422 not a PNG, too many pixels or broken, 502 no usable answer, 503 no model or
    it cannot be reached, 504 it took too long."""
    if reader is None:
        raise HTTPException(503, "no vision model is configured")
    await run_in_threadpool(session.rollback)  # no transaction is open while the body arrives
    content = await read_capped(request, MAX_SCREEN_BYTES)
    try:
        check_screen(content)
        task = await run_in_threadpool(
            screen.propose_task,
            session,
            reader,
            content,
            org_id=reviewer.org_id,
            actor=reviewer.actor,
        )
    except ScreenRefused as exc:
        raise HTTPException(422, str(exc)) from None
    except DocumentUnreadable as exc:
        raise _unreadable(exc.code) from None
    except OcrUnavailable:
        raise HTTPException(503, "the vision model cannot be reached") from None
    except screen.ModelFailed:
        raise HTTPException(502, "the vision model failed") from None
    return ProposalOut(title=task.masked_title, urgency=task.urgency)


def _unreadable(code: Unreadable) -> HTTPException:
    if code is Unreadable.TIMEOUT:
        return HTTPException(504, "the vision model took too long")
    if code is Unreadable.INVALID_MODEL_OUTPUT:
        return HTTPException(502, "the vision model gave no usable answer")
    return HTTPException(422, "the picture cannot be read")
