"""FastAPI entry point."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.drafts import router as drafts_router
from app.api.extractions import router as extractions_router

app = FastAPI(title="AI Inbox & Document Assistant")
app.include_router(drafts_router)
app.include_router(extractions_router)


def _encodable(part: Any) -> Any:
    return part.encode("utf-8", "replace").decode() if isinstance(part, str) else part


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without the input. FastAPI's own handler repeats it, and fails with a 500 on text that is
    not valid Unicode (a lone surrogate)."""
    errors = [
        {"type": e["type"], "loc": [_encodable(p) for p in e["loc"]], "msg": _encodable(e["msg"])}
        for e in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
