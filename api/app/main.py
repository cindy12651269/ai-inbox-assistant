"""FastAPI entry point."""

from __future__ import annotations

from fastapi import FastAPI

from app.api.drafts import router as drafts_router
from app.api.extractions import router as extractions_router

app = FastAPI(title="AI Inbox & Document Assistant")
app.include_router(drafts_router)
app.include_router(extractions_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
