"""Organizations and their members (task 2.2, ADR 0025).

`add_member` is for the operator's command line, connected as the owner: the app's own role can
only read these tables.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Member, Org
from app.db.org import bind_org
from app.domain.ids import is_uuid, is_valid_org_id

ROLES = ("owner", "reviewer")
ACTOR = "system:create_org"
PUBLIC_ORG = "demo-shared"  # what every demo visitor sees; nobody signs in to it


class Refused(ValueError):
    """Safe to print: it names no user and no other org."""


def add_member(session: Session, *, org_id: str, name: str, user_id: uuid.UUID, role: str) -> bool:
    """Make `user_id` a member of `org_id`, creating the org if needed. False if already so:
    running it again changes nothing. Never moves a user or changes a role. Commits."""
    if not is_valid_org_id(org_id) or is_uuid(org_id) or org_id == PUBLIC_ORG:
        raise Refused("the org id must be a lowercase slug, and not the public demo's")
    if role not in ROLES:
        raise Refused(f"the role must be one of: {', '.join(ROLES)}")
    bind_org(session, org_id)
    member = session.scalar(select(Member).where(Member.user_id == user_id))
    if member is not None:
        if (member.org_id, member.role) != (org_id, role):
            raise Refused("this user is already a member with another org or role; nothing changed")
        session.rollback()
        return False
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        session.add(Org(org_id=org_id, name=name.strip()[:200] or org_id))
        session.flush()
        record(session, actor=ACTOR, action="org.create", entity=f"org:{org_id}")
    session.add(Member(user_id=user_id, org_id=org_id, role=role))
    record(
        session,
        actor=ACTOR,
        action="org.member_add",
        entity=f"org:{org_id}",
        refs={"org_id": org_id, "user_id": user_id, "role": role},
    )
    session.commit()
    return True


def membership(session: Session, user_id: uuid.UUID) -> Member | None:
    """The signed-in user's own row. The caller has bound `app.user_id` (db.org.bind_user)."""
    return session.scalar(select(Member).where(Member.user_id == user_id))
