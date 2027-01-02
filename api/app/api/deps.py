"""Request dependencies: settings, database session, mail provider, clock and reviewer identity.

Every one can be overridden in tests through `app.dependency_overrides`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.auth.tokens import InvalidToken, KeysUnavailable, TokenVerifier
from app.config import Settings
from app.db.org import bind_org, bind_user
from app.db.session import make_engine, make_sessionmaker
from app.domain.mail import MailProvider
from app.domain.notify import Notifier
from app.llm.base import LLMConfigError
from app.llm.embeddings import Embedder, make_embedder
from app.notify.factory import make_notifier
from app.ocr.screen import ScreenReader, make_screen_reader
from app.retrieval.base import KnowledgeBase
from app.retrieval.postgres import PgKnowledgeBase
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


@lru_cache(maxsize=1)
def _embedder(settings: Settings) -> Embedder:
    return make_embedder(settings)  # one per process: an Ollama embedder keeps a connection pool


def get_embedder(settings: Annotated[Settings, Depends(get_settings)]) -> Embedder:
    return _embedder(settings)


def get_knowledge_base(
    settings: Annotated[Settings, Depends(get_settings)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
) -> KnowledgeBase:
    return PgKnowledgeBase(_factory(settings.require_database_url()), embedder)


@lru_cache(maxsize=1)
def _screen_reader(settings: Settings) -> ScreenReader | None:
    try:
        return make_screen_reader(settings)
    except LLMConfigError:
        return None


def get_screen_reader(settings: Annotated[Settings, Depends(get_settings)]) -> ScreenReader | None:
    """None: no vision model is configured."""
    return _screen_reader(settings)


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
    session: Annotated[Session, Depends(get_session)],
    verifier: Annotated[TokenVerifier | None, Depends(get_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> Reviewer:
    """Who is calling, with the request's session bound to their org.

    Only the Supabase access token in `Authorization` counts, in every environment: the user is the
    verified `sub`, the org and role come from `members`, and nothing else the client sends is
    looked at. Without a `SUPABASE_URL` there is nothing to check a token against, so all are
    refused.
    """
    user_id = _verified_user(verifier, authorization)
    bind_user(session, user_id)
    member = membership(session, user_id)
    if member is None:
        raise HTTPException(403, "this user belongs to no organization")
    bind_org(session, member.org_id)  # the same session the endpoint gets
    return Reviewer(id=str(user_id), org_id=member.org_id, role=member.role)


def _verified_user(verifier: TokenVerifier | None, authorization: str | None) -> uuid.UUID:
    scheme, _, token = (authorization or "").partition(" ")
    if verifier is None or scheme.lower() != "bearer":
        raise _unauthorized("sign in required")
    try:
        return verifier.user_id(token.strip())
    except InvalidToken:
        raise _unauthorized("the sign-in is not valid") from None
    except KeysUnavailable:
        raise HTTPException(503, "sign-in cannot be checked right now") from None


def get_user_id(
    verifier: Annotated[TokenVerifier | None, Depends(get_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> uuid.UUID:
    """The verified user alone, for the one endpoint that needs no membership."""
    return _verified_user(verifier, authorization)


def get_sign_in_address(
    _user: Annotated[uuid.UUID, Depends(get_user_id)],  # has checked the token
    verifier: Annotated[TokenVerifier | None, Depends(get_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> str | None:
    """The caller's own address, from their verified sign-in."""
    return verifier.address((authorization or "").partition(" ")[2].strip())


class TokenFirstRoute(APIRoute):
    """For routers of signed-in endpoints: the token is checked before the body is read.

    FastAPI parses the body before it resolves dependencies, so without this a malformed body is
    answered 422 (or 400) to a caller who has not signed in. Membership is still `get_reviewer`'s
    job, which checks the token again.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        if self.body_field is None:
            return handler

        async def token_first(request: Request) -> Response:
            overrides = request.app.dependency_overrides

            def check() -> None:  # off the event loop: it may fetch the signing keys
                if get_verifier in overrides:
                    verifier = overrides[get_verifier]()
                else:
                    verifier = get_verifier(overrides.get(get_settings, get_settings)())
                _verified_user(verifier, request.headers.get("authorization"))

            await run_in_threadpool(check)
            return await handler(request)

        return token_first


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[Session, Depends(get_session)]
ProviderDep = Annotated[MailProvider, Depends(get_provider)]
ReviewerDep = Annotated[Reviewer, Depends(get_reviewer)]
UserDep = Annotated[uuid.UUID, Depends(get_user_id)]
SignInAddressDep = Annotated[str | None, Depends(get_sign_in_address)]
NotifierDep = Annotated[Notifier | None, Depends(get_notifier)]
EmbedderDep = Annotated[Embedder, Depends(get_embedder)]
KnowledgeBaseDep = Annotated[KnowledgeBase, Depends(get_knowledge_base)]
ScreenReaderDep = Annotated[ScreenReader | None, Depends(get_screen_reader)]
ClockDep = Annotated[object, Depends(get_clock)]
