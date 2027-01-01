"""Stop switches (task 2.11, ADR 0039): pause the org, pause a contact, opt a contact out. Not mounted
in the public demo.

Any member may stop something, and resume a contact. Only an owner may resume the org. A contact is
named by a message it sent: no address is ever part of a request.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import ClockDep, Reviewer, ReviewerDep, SessionDep, TokenFirstRoute
from app.domain.send_queue import reviewer_uuid
from app.services import automation as service
from app.services.review import NotFound, utc

router = APIRouter(tags=["automation"], route_class=TokenFirstRoute)


class OrgPauseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)  # what the page showed; 0 if the org was never paused


class AutomationOut(BaseModel):
    paused: bool
    changed_by: uuid.UUID | None  # a user id, as in the audit log: the app stores no names
    changed_by_you: bool
    changed_at: datetime | None
    version: int
    may_resume: bool


class ContactOut(BaseModel):
    email: str
    known: bool  # False: there is no contact row, so no consent either
    consents: list[str]
    revoked: list[str]
    opted_out: bool
    paused: bool
    paused_by: uuid.UUID | None
    paused_by_you: bool
    paused_at: datetime | None


def _automation(state: service.OrgPause, reviewer: Reviewer) -> AutomationOut:
    return AutomationOut(
        paused=state.paused,
        changed_by=reviewer_uuid(state.changed_by or ""),
        changed_by_you=state.changed_by == reviewer.actor,
        changed_at=state.changed_at,
        version=state.version,
        may_resume=reviewer.role == "owner",
    )


@router.get("/automation", response_model=AutomationOut)
def get_automation(session: SessionDep, reviewer: ReviewerDep) -> AutomationOut:
    return _automation(service.org_pause(session, reviewer.org_id), reviewer)


def _set_org(session: Session, reviewer: Reviewer, clock, body: OrgPauseIn, *, paused: bool) -> AutomationOut:
    try:
        state, _ = service.set_org_pause(
            session,
            org_id=reviewer.org_id,
            paused=paused,
            expected_version=body.expected_version,
            actor=reviewer.actor,
            now=clock(),
        )
    except service.Stale as exc:
        raise HTTPException(409, str(exc)) from None
    return _automation(state, reviewer)


@router.post("/automation/pause", response_model=AutomationOut)
def pause_org(body: OrgPauseIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep) -> AutomationOut:
    """Nothing leaves until an owner resumes. 409: it was changed since the page was loaded."""
    return _set_org(session, reviewer, clock, body, paused=True)


@router.post("/automation/resume", response_model=AutomationOut)
def resume_org(
    body: OrgPauseIn, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> AutomationOut:
    """403 not an owner, 409 it was changed since the page was loaded."""
    if reviewer.role != "owner":
        raise HTTPException(403, "only an owner may resume sending")
    return _set_org(session, reviewer, clock, body, paused=False)


def _contact(session: Session, reviewer: Reviewer, message_id: uuid.UUID) -> ContactOut:
    try:
        address = service.sender_of(session, reviewer.org_id, message_id)
    except NotFound:
        raise HTTPException(404, "message not found") from None
    contact = service.contact_of(session, reviewer.org_id, address)
    if contact is None:
        return ContactOut(
            **{"email": address, "known": False, "consents": [], "revoked": [], "opted_out": False},
            **{"paused": False, "paused_by": None, "paused_by_you": False, "paused_at": None},
        )
    return ContactOut(
        email=address,
        known=True,
        consents=sorted(contact.consents),
        revoked=sorted(contact.revoked),
        opted_out=contact.opted_out,
        paused=contact.paused,
        paused_by=reviewer_uuid(contact.paused_by or ""),
        paused_by_you=contact.paused_by == reviewer.actor,
        paused_at=utc(contact.paused_at),
    )


@router.get("/messages/{message_id}/contact", response_model=ContactOut)
def get_contact(message_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep) -> ContactOut:
    """What is stored about the sender of this message. 404: no such message."""
    return _contact(session, reviewer, message_id)


def _change(session: Session, reviewer: Reviewer, message_id: uuid.UUID, work) -> ContactOut:
    try:
        work(session, org_id=reviewer.org_id, message_id=message_id, actor=reviewer.actor)
    except NotFound:
        raise HTTPException(404, "message not found") from None
    except service.NoContact as exc:
        raise HTTPException(409, str(exc)) from None
    return _contact(session, reviewer, message_id)


@router.post("/messages/{message_id}/contact/pause", response_model=ContactOut)
def pause_contact(
    message_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ContactOut:
    """409: the sender is not a contact, so nothing can leave to them anyway."""

    def work(*args, **kwargs):
        service.set_contact_pause(*args, **kwargs, paused=True, now=clock())

    return _change(session, reviewer, message_id, work)


@router.post("/messages/{message_id}/contact/resume", response_model=ContactOut)
def resume_contact(
    message_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ContactOut:
    def work(*args, **kwargs):
        service.set_contact_pause(*args, **kwargs, paused=False, now=clock())

    return _change(session, reviewer, message_id, work)


@router.post("/messages/{message_id}/contact/opt-out", response_model=ContactOut)
def opt_out_contact(
    message_id: uuid.UUID, session: SessionDep, reviewer: ReviewerDep, clock: ClockDep
) -> ContactOut:
    """Every channel, at once, and for good: no route takes it back."""

    def work(*args, **kwargs):
        service.opt_out(*args, **kwargs, now=clock())

    return _change(session, reviewer, message_id, work)
