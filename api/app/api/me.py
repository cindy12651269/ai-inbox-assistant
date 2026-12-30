"""Who is signed in (task 2.1). Not mounted in the public demo."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import ReviewerDep, SessionDep, SettingsDep
from app.db.models import Org

router = APIRouter(tags=["me"])


class OrgOut(BaseModel):
    id: str
    name: str


class MeOut(BaseModel):
    org: OrgOut
    role: str
    mail_provider: str  # "fake" sends nothing; anything else sends real mail


@router.get("/me", response_model=MeOut)
def me(session: SessionDep, reviewer: ReviewerDep, settings: SettingsDep) -> MeOut:
    name = session.scalar(select(Org.name).where(Org.org_id == reviewer.org_id))
    return MeOut(
        org=OrgOut(id=reviewer.org_id, name=name or reviewer.org_id),
        role=reviewer.role,
        mail_provider=settings.mail_provider,
    )
