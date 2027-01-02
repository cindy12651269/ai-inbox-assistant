"""FastAPI entry point."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.audit import router as audit_router
from app.api.automation import router as automation_router
from app.api.billing import router as billing_router
from app.api.contacts import router as contacts_router
from app.api.demo import add_demo
from app.api.drafts import router as drafts_router
from app.api.extractions import router as extractions_router
from app.api.intake import router as intake_router
from app.api.kb import query_router as kb_query_router
from app.api.kb import router as kb_router
from app.api.me import router as me_router
from app.api.memories import router as memories_router
from app.api.messages import router as messages_router
from app.api.notices import router as notices_router
from app.api.orgs import router as orgs_router
from app.api.screen import router as screen_router
from app.api.tasks import router as tasks_router
from app.api.usage import router as usage_router
from app.api.voice import router as voice_router
from app.config import Settings
from app.db.role_check import require_safe_role


def _encodable(part: Any) -> Any:
    return part.encode("utf-8", "replace").decode() if isinstance(part, str) else part


async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without the input. FastAPI's own handler repeats it, and fails with a 500 on text that is
    not valid Unicode (a lone surrogate)."""
    errors = [
        {"type": e["type"], "loc": [_encodable(p) for p in e["loc"]], "msg": _encodable(e["msg"])}
        for e in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


def without_query(entry: logging.LogRecord) -> bool:
    """Cuts the query off the path in uvicorn's access log: a search may be an email address."""
    if isinstance(entry.args, tuple) and len(entry.args) == 5:
        client, method, path, version, status = entry.args
        entry.args = (client, method, str(path).partition("?")[0], version, status)
    return True


def health() -> dict[str, str]:
    return {"status": "ok"}


def create_app(settings: Settings) -> FastAPI:
    """The review API, or with DEMO_MODE=true only the public demo: the review API and the API's own
    documentation pages are then not there at all (ADR 0015)."""
    title = "AI Inbox & Document Assistant"
    logging.getLogger("uvicorn.access").addFilter(without_query)  # the same function is added once

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # The second layer behind start.sh, for any other way of starting the app.
        if settings.app_env == "production":
            require_safe_role(settings.database_url)
            if not settings.demo_mode and not settings.supabase_url:
                raise RuntimeError("the review API needs SUPABASE_URL in production")
        yield

    if settings.demo_mode:
        app = FastAPI(title=title, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
        add_demo(app, settings)
    else:
        app = FastAPI(title=title, lifespan=lifespan)
        app.include_router(me_router)
        app.include_router(messages_router)
        app.include_router(audit_router)
        app.include_router(automation_router)
        app.include_router(billing_router)
        app.include_router(contacts_router)
        app.include_router(drafts_router)
        app.include_router(extractions_router)
        app.include_router(intake_router)
        app.include_router(kb_router)
        app.include_router(kb_query_router)
        app.include_router(memories_router)
        app.include_router(notices_router)
        app.include_router(orgs_router)
        app.include_router(screen_router)
        app.include_router(tasks_router)
        app.include_router(usage_router)
        app.include_router(voice_router)
    app.exception_handler(RequestValidationError)(invalid_request)
    app.get("/health")(health)
    return app


app = create_app(Settings.from_env())
