"""The voice agent's webhook (task 3.1, ADR 0049). Not mounted in the public demo.

It has no user: the signature is the only thing that lets a request in, checked here as well as in the
gateway, and the org comes from `VOICE_ORG_ID`, never from the request. A refusal after a good signature
is logged as a code only."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.body import read_capped
from app.api.deps import ClockDep, KnowledgeBaseDep, NotifierDep, SessionDep, SettingsDep
from app.db.models import Org
from app.db.org import bind_org
from app.domain.voice import MAX_BODY_BYTES, CallEnded, ToolRequest
from app.services import voice
from app.services.notify import notify_task
from app.voice import vapi

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])


def _refuse(status: int, code: str, detail: str) -> HTTPException:
    log.warning("voice request refused: %s", code)  # nothing of the request
    return HTTPException(status, detail)


@router.post("/vapi")
async def vapi_message(
    request: Request,
    background: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
    clock: ClockDep,
    knowledge: KnowledgeBaseDep,
    notifier: NotifierDep,
) -> dict[str, Any]:
    """200 with the tools' results, or with nothing for any other message; 400 signature, 413, 422 not in
    the documented format, 503 not set up. A tool that fails is still a 200: see `vapi.answer`."""
    if settings.voice is None:
        raise HTTPException(503, "the voice agent is not configured")
    body = await read_capped(request, MAX_BODY_BYTES)
    if not vapi.verified(settings.voice.secret, request.headers, body, now_s=clock().timestamp()):
        raise HTTPException(400, "the signature is missing, wrong or too old")
    try:
        message = vapi.read(body)
    except vapi.InvalidMessage:
        raise _refuse(422, "invalid_message", "not a known message") from None
    if message is None:
        return {}
    org_id = settings.voice.org_id

    def take() -> voice.Handled:
        _bind(session, org_id)
        if isinstance(message, CallEnded):
            voice.end_call(session, message, org_id=org_id, platform=vapi.PLATFORM)
            return voice.Handled()
        assert isinstance(message, ToolRequest)
        return voice.run_tools(
            session, message, org_id=org_id, platform=vapi.PLATFORM, knowledge=knowledge, clock=clock
        )

    def notify(ids: list[uuid.UUID]) -> None:
        for task in voice.tasks_of(session, org_id, ids):
            notify_task(session, notifier, task, link_base=settings.app_base_url)

    handled = await run_in_threadpool(take)
    if handled.new_tasks and notifier is not None:
        background.add_task(notify, handled.new_tasks)  # after the answer: the caller is waiting
    return vapi.answer(handled.answers) if handled.answers else {}


def _bind(session: Session, org_id: str) -> None:
    bind_org(session, org_id)
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        raise _refuse(503, "unknown_org", "the voice agent is not configured")
