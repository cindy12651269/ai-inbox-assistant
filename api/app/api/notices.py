"""A member's own notices by email (task 2.15, ADR 0047). Not mounted in the public demo.

Each route is about the caller alone: no request can name another member, and the address is the one
in the caller's verified sign-in, never a field of the request.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import (
    ClockDep,
    Reviewer,
    ReviewerDep,
    SessionDep,
    SettingsDep,
    SignInAddressDep,
    TokenFirstRoute,
)
from app.config import Settings
from app.domain.notices import NoticeKind, is_address, may_have
from app.services import notices as service
from app.services.orgs import membership

router = APIRouter(prefix="/notices", tags=["notices"], route_class=TokenFirstRoute)
NOT_CONFIGURED = "email is not set up on this server"


class NoticesOut(BaseModel):
    configured: bool  # email is set up on this server
    invoice: bool
    digest: bool
    may_have_invoice: bool  # only an owner gets them
    address: str | None  # the caller's own, where the notices go; null while all are off
    sign_in_address: str | None  # where they would go if one were turned on now
    digest_hour: int | None  # UTC


class NoticeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    on: bool


def _state(session: Session, reviewer: Reviewer, settings: Settings, address: str | None) -> NoticesOut:
    row = service.setting_of(session, reviewer.org_id, uuid.UUID(reviewer.id))
    return NoticesOut(
        configured=settings.notices is not None,
        invoice=row is not None and row.invoice,
        digest=row is not None and row.digest,
        may_have_invoice=may_have(NoticeKind.INVOICE, reviewer.role),
        address=row.email if row else None,
        sign_in_address=address if is_address(address) else None,
        digest_hour=settings.notices.digest_hour if settings.notices else None,
    )


@router.get("", response_model=NoticesOut)
def read_own(
    session: SessionDep, reviewer: ReviewerDep, settings: SettingsDep, address: SignInAddressDep
) -> NoticesOut:
    return _state(session, reviewer, settings, address)


@router.put("/{kind}", response_model=NoticesOut)
def set_own(
    kind: NoticeKind,
    body: NoticeIn,
    session: SessionDep,
    reviewer: ReviewerDep,
    settings: SettingsDep,
    address: SignInAddressDep,
    clock: ClockDep,
) -> NoticesOut:
    """Turning one off always works. 409: not for this member. 503: email is not set up."""
    if body.on and settings.notices is None:
        raise HTTPException(503, NOT_CONFIGURED)
    member = membership(session, uuid.UUID(reviewer.id))
    if member is None:  # removed since the check a moment ago
        raise HTTPException(403, "this user belongs to no organization")
    try:
        service.set_notice(session, member=member, kind=kind, on=body.on, address=address, now=clock())
    except service.Refused as exc:
        raise HTTPException(409, str(exc)) from None
    return _state(session, reviewer, settings, address)
