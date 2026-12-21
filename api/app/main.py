"""FastAPI entry point."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.demo import add_demo
from app.api.drafts import router as drafts_router
from app.api.extractions import router as extractions_router
from app.api.memories import router as memories_router
from app.api.tasks import router as tasks_router
from app.config import Settings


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


def health() -> dict[str, str]:
    return {"status": "ok"}


def create_app(settings: Settings) -> FastAPI:
    """The review API, or with DEMO_MODE=true only the public demo: the review API with its dev
    identity, and the API's own documentation pages, are then not there at all (ADR 0015)."""
    title = "AI Inbox & Document Assistant"
    if settings.demo_mode:
        app = FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)
        add_demo(app, settings)
    else:
        app = FastAPI(title=title)
        app.include_router(drafts_router)
        app.include_router(extractions_router)
        app.include_router(memories_router)
        app.include_router(tasks_router)
    app.exception_handler(RequestValidationError)(invalid_request)
    app.get("/health")(health)
    return app


app = create_app(Settings.from_env())
