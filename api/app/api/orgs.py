"""A new user makes their organization (task 2.3, ADR 0027). Not mounted in the public demo.

The one endpoint for a signed-in user with no membership. The user is the token's verified `sub`;
of the body only the name is read."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import SessionDep, TokenFirstRoute, UserDep
from app.api.me import OrgOut
from app.domain.orgs import InvalidOrgName, clean_org_name
from app.services import orgs

router = APIRouter(prefix="/orgs", tags=["orgs"], route_class=TokenFirstRoute)


class NewOrgIn(BaseModel):
    name: str = Field(max_length=1000)  # a bound on the input; the real limit is checked below


class NewOrgOut(BaseModel):
    org: OrgOut
    role: str


@router.post("", response_model=NewOrgOut, status_code=201)
def create_org(body: NewOrgIn, session: SessionDep, user_id: UserDep) -> NewOrgOut:
    """401 not signed in, 409 already a member of an organization, 422 a name that cannot be used."""
    try:
        name = clean_org_name(body.name)
    except InvalidOrgName as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        org_id = orgs.create_own_org(session, user_id, name)
    except orgs.AlreadyMember:
        raise HTTPException(409, "you already belong to an organization") from None
    return NewOrgOut(org=OrgOut(id=org_id, name=name), role="owner")
