"""Request dependencies: settings, database session, mail provider, clock and reviewer identity.

Every one can be overridden in tests through `app.dependency_overrides`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session, sessionmaker

from app.auth.tokens import InvalidToken, KeysUnavailable, TokenVerifier
from app.config import Settings
from app.db.org import bind_org, bind_user
from app.db.session import make_engine, make_sessionmaker
from app.domain.ids import is_valid_ref_id
from app.domain.mail import MailProvider
from app.domain.notify import Notifier
from app.notify.factory import make_notifier
from app.send.providers import make_provider
from app.services.orgs import membership


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache(maxsize=1)
def _factory(url: str) -> sessionmaker[Session]:
    return make_sessionmaker(make_engine(url))


def get_session(settings: Annotated[Settings, Depends(get_settings)]) -> Iterator[Session]:
    with _factory(settings.require_database_url())() as session:
        yield session


def get_provider(settings: Annotated[Settings, Depends(get_settings)]) -> MailProvider:
    return make_provider(settings)


def get_notifier(settings: Annotated[Settings, Depends(get_settings)]) -> Notifier | None:
    return make_notifier(settings)


def get_clock():
    return lambda: datetime.now(UTC)


@dataclass(frozen=True)
class Reviewer:
    id: str
    org_id: str
    role: str = "reviewer"  # both roles may review; nothing differs yet

    @property
    def actor(self) -> str:
        return f"reviewer:{self.id}"


@lru_cache(maxsize=1)
def _verifier(supabase_url: str) -> TokenVerifier:
    return TokenVerifier(supabase_url)  # one per process: it caches the signing keys


def get_verifier(settings: Annotated[Settings, Depends(get_settings)]) -> TokenVerifier | None:
    return _verifier(settings.supabase_url) if settings.supabase_url else None


def get_reviewer(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_session)],
    verifier: Annotated[TokenVerifier | None, Depends(get_verifier)],
    authorization: Annotated[str | None, Header()] = None,
    x_dev_reviewer: Annotated[str | None, Header()] = None,
    x_dev_org: Annotated[str | None, Header()] = None,
) -> Reviewer:
    """Who is calling, with the request's session bound to their org.

    A request with `Authorization` is judged by its token alone: the user is the verified `sub`, the
    org and role come from `members`, and nothing else the client sends is looked at.

    TEMPORARY until the last step of task 2.2: without it, the dev headers `X-Dev-Reviewer` and
    `X-Dev-Org` are accepted when DEV_REVIEWER_HEADER_ENABLED=true and APP_ENV is not production.
    """
    if authorization is not None:
        return _signed_in(session, verifier, authorization)
    if not settings.dev_identity_allowed:
        raise _unauthorized("sign in required")
    if not is_valid_ref_id(x_dev_reviewer) or not is_valid_ref_id(x_dev_org):
        raise HTTPException(401, "X-Dev-Reviewer and X-Dev-Org must be lowercase slugs or UUIDs")
    bind_org(session, x_dev_org)  # the same session the endpoint gets
    return Reviewer(id=x_dev_reviewer, org_id=x_dev_org)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def _signed_in(session: Session, verifier: TokenVerifier | None, authorization: str) -> Reviewer:
    scheme, _, token = authorization.partition(" ")
    if verifier is None or scheme.lower() != "bearer":
        raise _unauthorized("sign in required")
    try:
        user_id = verifier.user_id(token.strip())
    except InvalidToken:
        raise _unauthorized("the sign-in is not valid") from None
    except KeysUnavailable:
        raise HTTPException(503, "sign-in cannot be checked right now") from None
    bind_user(session, user_id)
    member = membership(session, user_id)
    if member is None:
        raise HTTPException(403, "this user belongs to no organization")
    bind_org(session, member.org_id)
    return Reviewer(id=str(user_id), org_id=member.org_id, role=member.role)


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[Session, Depends(get_session)]
ProviderDep = Annotated[MailProvider, Depends(get_provider)]
ReviewerDep = Annotated[Reviewer, Depends(get_reviewer)]
NotifierDep = Annotated[Notifier | None, Depends(get_notifier)]
ClockDep = Annotated[object, Depends(get_clock)]
