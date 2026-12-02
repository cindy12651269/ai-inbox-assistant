"""FastAPI entry point. Persistence comes in task 1.5; drafts are in memory for now."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.domain.drafts import Action, Draft, InvalidTransition, transition

app = FastAPI(title="AI Inbox & Document Assistant")

_DRAFTS: dict[str, Draft] = {}


class ReviewRequest(BaseModel):
    action: Action
    actor: str
    new_body: str | None = None


class DraftOut(BaseModel):
    id: str
    message_id: str
    body: str
    status: str
    reviewed_by: str | None


def _out(d: Draft) -> DraftOut:
    return DraftOut(
        id=d.id,
        message_id=d.message_id,
        body=d.body,
        status=d.status.value,
        reviewed_by=d.reviewed_by,
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/drafts/{draft_id}/review", response_model=DraftOut)
def review(draft_id: str, req: ReviewRequest) -> DraftOut:
    if req.action is Action.SEND:
        raise HTTPException(400, "sending happens in the send layer, not the review endpoint")
    draft = _DRAFTS.get(draft_id)
    if draft is None:
        raise HTTPException(404, "draft not found")
    try:
        updated, _event = transition(draft, req.action, req.actor, new_body=req.new_body)
    except InvalidTransition as exc:
        raise HTTPException(409, str(exc)) from exc
    _DRAFTS[draft_id] = updated
    return _out(updated)
