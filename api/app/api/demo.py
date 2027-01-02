"""The public demo (ADR 0015): one page and its endpoints, mounted only with DEMO_MODE=true.

A visitor is whoever holds a cookie signed with DEMO_SECRET, and sees only that cookie's org.
There is no route that sends anything."""

from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import drafts, extractions
from app.api.deps import ClockDep, Reviewer, SessionDep, SettingsDep, _factory, get_settings
from app.config import Settings
from app.db.models import AuditLog, DraftRecord, Message
from app.db.org import bind_org, org_scope
from app.domain.demo import Limits, Refusal, hash_address, read_visitor, sign_visitor
from app.flow.defaults import default_deps
from app.flow.state import FlowDeps
from app.llm.base import LLMRateLimited
from app.services import demo, demo_app, review
from app.services.triage import triage_message

COOKIE = "demo_visitor"
STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 32_768
MAX_SUBJECT = 200
MAX_EMAIL = 2000
PURGE_EVERY_S = 300.0
MAX_DOWNLOADS = 20  # each one writes an audit row
# The masker reads "INV-2026-0981" as a phone number; this shape, as a whole value, is not one.
_DOCUMENT_NUMBER = re.compile(r"(?:INV|QUO|Q|PO)-20[23][0-9]-[0-9]{3,4}")
AUDIT_SHOWN = 100
MESSAGES = {
    Refusal.VISITOR: "You have reached the hourly limit for this demo. Please try again later.",
    Refusal.DAILY: "The demo's daily limit is reached. Please try again tomorrow.",
    Refusal.BUSY: "The demo is busy. Please try again in a minute.",
}
PROVIDER_LIMIT = "The daily limit is reached, or the demo is busy. Please try again later."
MODEL_FAILED = "The model could not answer this time. Nothing was drafted."
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

log = logging.getLogger(__name__)
server_log = logging.getLogger("uvicorn.error")  # the one logger whose info lines the server shows
router = APIRouter(prefix="/demo")
_last_purge = 0.0


class StartIn(BaseModel):
    """Empty, but it makes the request JSON, which another site's form cannot send."""

    model_config = ConfigDict(extra="forbid")


class EmailIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=MAX_SUBJECT)
    body: str = Field(min_length=1, max_length=MAX_EMAIL)


@lru_cache(maxsize=1)
def _deps(url: str) -> FlowDeps:
    from dataclasses import replace

    deps = default_deps(get_settings(), sessions=_factory(url))
    return replace(deps, kb=demo_app.SharedKnowledgeBase(deps.kb))


def get_demo_deps(settings: SettingsDep) -> FlowDeps:
    return _deps(settings.require_database_url())


DemoDeps = Annotated[FlowDeps, Depends(get_demo_deps)]


def purged(session: SessionDep, clock: ClockDep) -> None:
    """Expired visitors are deleted when the app is next used, at most every few minutes."""
    global _last_purge
    if time.monotonic() - _last_purge < PURGE_EVERY_S:
        return
    _last_purge = time.monotonic()
    try:
        demo.purge_expired(session, now=clock())
    except Exception as exc:  # never the visitor's problem; the next sweep tries again
        session.rollback()
        log.warning("demo purge failed: %s", type(exc).__name__)


def current_visitor(
    request: Request, settings: SettingsDep, session: SessionDep, clock: ClockDep
) -> str | None:
    org_id = read_visitor(settings.demo_secret, request.cookies.get(COOKIE, ""))
    if org_id is None or not demo.is_active(session, org_id, now=clock()):
        return None
    bind_org(session, org_id)
    return org_id


Visitor = Annotated[str | None, Depends(current_visitor)]


def required_visitor(org_id: Visitor) -> Reviewer:
    if org_id is None:
        raise HTTPException(401, "Your demo session has ended. Reload the page.")
    return Reviewer(id=demo_app.VISITOR, org_id=org_id)


Required = Annotated[Reviewer, Depends(required_visitor)]


def _set_cookie(response: Response, settings: Settings, org_id: str) -> None:
    response.set_cookie(
        COOKIE,
        sign_visitor(settings.demo_secret, org_id),
        max_age=settings.demo_ttl_hours * 3600,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )


def _forwarded(request: Request) -> list[str]:
    lines = ",".join(request.headers.getlist("x-forwarded-for"))
    return [p.strip() for p in lines.split(",") if p.strip()]


def _address(request: Request, hops: int) -> str:
    """The visitor's address. Behind `hops` proxies it is that many places from the end of
    X-Forwarded-For; anything before it was written by the visitor and is not trusted."""
    forwarded = _forwarded(request)
    if hops and len(forwarded) >= hops:
        return forwarded[-hops]
    return request.client.host if request.client else "unknown"


def _new_visitor(session: Session, settings: Settings, response: Response, now) -> str:
    try:
        org_id = demo_app.new_visitor(session, now=now, ttl=timedelta(hours=settings.demo_ttl_hours))
    except demo_app.NoSessionsLeft:
        raise HTTPException(429, MESSAGES[Refusal.DAILY]) from None
    bind_org(session, org_id)
    _set_cookie(response, settings, org_id)
    return org_id


def _extraction(session: Session, x) -> dict[str, Any]:
    return extractions._detail(session, x).model_dump(mode="json")


def _state(session: Session, settings: Settings, deps: FlowDeps, org_id: str | None) -> dict[str, Any]:
    emails: list[dict[str, Any]] = []
    audit: list[dict[str, Any]] = []
    if org_id is None:
        with org_scope(session, demo_app.SHARED_ORG):
            samples = [_extraction(session, x) for x in demo_app.shared_samples(session)]
    else:
        query = select(Message).where(Message.org_id == org_id).order_by(Message.created_at.desc())
        by_message = {
            d.message_id: d for d in session.scalars(select(DraftRecord).where(DraftRecord.org_id == org_id))
        }
        for message in session.scalars(query):
            draft = by_message.get(message.id)
            emails.append(
                {
                    "subject": message.subject,
                    "body": message.body,
                    "status": message.triage_status,
                    "draft": drafts._detail(draft, message).model_dump(mode="json") if draft else None,
                }
            )
        own = session.scalars(
            select(extractions.Extraction)
            .where(extractions.Extraction.org_id == org_id)
            .order_by(extractions.Extraction.created_at, extractions.Extraction.id)
        ).all()
        samples = [_extraction(session, x) for x in own]
        rows = session.scalars(
            select(AuditLog)
            .where(demo.audit_of(session, org_id))
            .order_by(AuditLog.created_at.desc())
            .limit(AUDIT_SHOWN)
        )
        audit = [
            {
                "at": review.utc(r.created_at).isoformat(timespec="seconds"),
                "actor": r.actor,
                "action": r.action,
                "model": r.model,
                "tokens": r.tokens,
                "details": r.payload,
            }
            for r in rows
        ]
    return {
        "started": org_id is not None,
        "model": "offline keyword baseline, not a model" if deps.llm.is_baseline else deps.llm.model,
        "expires_hours": settings.demo_ttl_hours,
        "max_subject": MAX_SUBJECT,
        "max_email": MAX_EMAIL,
        "emails": emails,
        "extractions": samples,
        "audit": audit,
    }


@router.get("/state", dependencies=[Depends(purged)])
def state(
    request: Request, session: SessionDep, settings: SettingsDep, deps: DemoDeps, org_id: Visitor
) -> dict[str, Any]:
    # A count, never an address: it is how DEMO_PROXY_HOPS is found on a new host (docs/deploy.md).
    server_log.info("x-forwarded-for entries: %d", len(_forwarded(request)))
    return _state(session, settings, deps, org_id)


@router.post("/start", dependencies=[Depends(purged)])
def start(
    _: StartIn,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    deps: DemoDeps,
    org_id: Visitor,
    clock: ClockDep,
) -> dict[str, Any]:
    """Give the visitor their own copy of the sample attachments."""
    org_id = org_id or _new_visitor(session, settings, response, clock())
    return _state(session, settings, deps, org_id)


@router.post("/emails", dependencies=[Depends(purged)])
def submit(
    email: EmailIn,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    deps: DemoDeps,
    org_id: Visitor,
    clock: ClockDep,
):
    """Classify the email and draft a reply from the knowledge base. Nothing is ever sent."""
    subject, body = demo_app.clean(email.subject), demo_app.clean(email.body)
    if not subject or not body:
        raise HTTPException(422, "Write a subject and a message.")
    now = clock()
    limits = Limits(
        daily_emails=settings.demo_daily_cap,
        visitor_hourly_emails=settings.demo_visitor_hourly_cap,
        daily_tokens=settings.demo_tokens_per_day,
        minute_tokens=settings.demo_tokens_per_minute,
        reserve_tokens=settings.demo_reserve_tokens,
        daily_requests=settings.demo_requests_per_day,
    )
    address = hash_address(settings.demo_secret, _address(request, settings.demo_proxy_hops))
    # Asked first, so that a refused new visitor does not use up one of the day's emails.
    if org_id is None and not demo_app.sessions_left(session, now=now):
        raise HTTPException(429, MESSAGES[Refusal.DAILY])
    reserved = demo.reserve(session, ip_hash=address, now=now, limits=limits)
    if isinstance(reserved, Refusal):
        raise HTTPException(429, MESSAGES[reserved])
    org_id = org_id or _new_visitor(session, settings, response, now)
    message_id = demo_app.add_email(session, org_id=org_id, subject=subject, body=body, now=now)
    try:
        triage_message(session, message_id, deps)
    except LLMRateLimited:
        return _failed(response, 429, PROVIDER_LIMIT)
    except Exception as exc:  # the flow audited it; the type is enough for the log
        log.warning("demo triage failed: %s", type(exc).__name__)
        return _failed(response, 502, MODEL_FAILED)
    if (tokens := demo.run_tokens(session, message_id)) is not None:
        demo.settle(session, reserved, tokens)
    return _state(session, settings, deps, org_id)


def _failed(response: Response, status: int, message: str) -> JSONResponse:
    """An error that keeps the cookie set on `response`, so the visitor keeps the session."""
    failed = JSONResponse({"detail": message}, status_code=status)
    failed.raw_headers.extend(h for h in response.raw_headers if h[0] == b"set-cookie")
    return failed


@router.post("/drafts/{draft_id}/approve")
def approve_draft(
    draft_id: uuid.UUID,
    req: drafts.ApproveIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    return drafts.approve(draft_id, req, session, visitor, clock, settings)


# What a visitor types in a review is stored, so it is cleaned like the email itself.
@router.post("/drafts/{draft_id}/edit")
def edit_draft(
    draft_id: uuid.UUID,
    req: drafts.EditIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    req = req.model_copy(update={"body": demo_app.clean(req.body)})
    return drafts.edit(draft_id, req, session, visitor, clock, settings)


@router.post("/drafts/{draft_id}/reject")
def reject_draft(
    draft_id: uuid.UUID,
    req: drafts.RejectIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    req = req.model_copy(update={"reason": demo_app.clean(req.reason)})
    if not req.reason:
        raise HTTPException(422, "rejecting requires a reason")
    return drafts.reject(draft_id, req, session, visitor, clock, settings)


@router.post("/extractions/{extraction_id}/approve")
def approve_extraction(
    extraction_id: uuid.UUID,
    req: extractions.ApproveIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    return extractions.approve(extraction_id, req, session, visitor, clock, settings)


# An ordinary amount such as "100000.00", which the masker would read as a phone number.
_AMOUNT = re.compile(r"[0-9]{1,7}\.[0-9]{2}")


def _clean_field(name: str, value: str | None) -> str | None:
    if not value or name not in ("vendor", "document_number", "total"):
        return value
    if name == "document_number" and _DOCUMENT_NUMBER.fullmatch(value.strip()):
        return value.strip()
    if name == "total" and _AMOUNT.fullmatch(value.strip().replace(",", "")):
        return value.strip()
    return demo_app.clean(value)


@router.post("/extractions/{extraction_id}/correct")
def correct_extraction(
    extraction_id: uuid.UUID,
    req: extractions.CorrectIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    # Dates and currencies are checked against their format. A total could still hold a phone number.
    fields = {name: _clean_field(name, value) for name, value in req.fields.items()}
    req = req.model_copy(update={"fields": fields})
    return extractions.correct(extraction_id, req, session, visitor, clock, settings)


@router.post("/extractions/{extraction_id}/reject")
def reject_extraction(
    extraction_id: uuid.UUID,
    req: extractions.RejectIn,
    session: SessionDep,
    visitor: Required,
    clock: ClockDep,
    settings: SettingsDep,
):
    req = req.model_copy(update={"reason": demo_app.clean(req.reason)})
    return extractions.reject(extraction_id, req, session, visitor, clock, settings)


@router.get("/extractions/{extraction_id}/document")
def document(extraction_id: uuid.UUID, session: SessionDep, visitor: Required):
    demo.lock(session)  # held until the download is audited, so concurrent opens cannot overshoot
    served = (
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.action == "document.download", AuditLog.payload["org_id"].as_string() == visitor.org_id
        )
    )
    if session.scalar(served) >= MAX_DOWNLOADS:
        session.rollback()
        raise HTTPException(429, "You have opened the sample files as often as this demo allows.")
    try:
        return extractions.download_document(extraction_id, session, visitor)
    finally:
        session.rollback()  # a refused download (404, 413) did not commit: let go of the lock


class _SmallBodies:
    """Refuses a large or unsized request body before it is read."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD"):
            length = dict(scope["headers"]).get(b"content-length", b"")
            if not length.isdigit() or int(length) > MAX_BODY_BYTES:
                refused = JSONResponse({"detail": "The request is too large."}, status_code=413)
                return await refused(scope, receive, send)
        return await self.app(scope, receive, send)


def add_demo(app: FastAPI, settings: Settings) -> None:
    app.include_router(router)
    app.add_middleware(_SmallBodies)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)  # a file download keeps its stricter policy
        if request.url.path.startswith("/demo"):
            response.headers["Cache-Control"] = "no-store"
        return response

    for path, name in (("/", "index.html"), ("/app.js", "app.js"), ("/style.css", "style.css")):
        app.get(path, include_in_schema=False)(_file(name))


def _file(name: str):
    def serve() -> FileResponse:
        return FileResponse(STATIC / name)

    return serve
