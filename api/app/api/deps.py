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

from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.ids import is_valid_ref_id
from app.domain.mail import MailProvider
from app.domain.notify import Notifier
from app.notify.factory import make_notifier
from app.send.providers import make_provider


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

    @property
    def actor(self) -> str:
        return f"reviewer:{self.id}"


def get_reviewer(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_session)],
    x_dev_reviewer: Annotated[str | None, Header()] = None,
    x_dev_org: Annotated[str | None, Header()] = None,
) -> Reviewer:
    """TEMPORARY dev-only identity until task 2.2 (Supabase Auth).

    The reviewer and org come from the `X-Dev-Reviewer` and `X-Dev-Org` headers. Fails closed: 401
    unless DEV_REVIEWER_HEADER_ENABLED=true and APP_ENV is not production. Both values must be a
    lowercase slug or UUID with no PII, because they are stored unmasked in the audit trail.
    """
    if not settings.dev_identity_allowed:
        raise HTTPException(401, "reviewer identity is not configured")
    if not is_valid_ref_id(x_dev_reviewer) or not is_valid_ref_id(x_dev_org):
        raise HTTPException(401, "X-Dev-Reviewer and X-Dev-Org must be lowercase slugs or UUIDs")
    bind_org(session, x_dev_org)  # the same session the endpoint gets
    return Reviewer(id=x_dev_reviewer, org_id=x_dev_org)


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[Session, Depends(get_session)]
ProviderDep = Annotated[MailProvider, Depends(get_provider)]
ReviewerDep = Annotated[Reviewer, Depends(get_reviewer)]
NotifierDep = Annotated[Notifier | None, Depends(get_notifier)]
ClockDep = Annotated[object, Depends(get_clock)]
