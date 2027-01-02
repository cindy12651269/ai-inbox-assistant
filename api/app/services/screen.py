"""A task proposed from a picture of the screen (task 5.2, ADR 0044). Nothing is stored but the audit
row of the model call, which holds nothing of the picture or of the answer."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.audit import record
from app.domain.ocr import DocumentUnreadable, ModelCall, OcrUnavailable
from app.domain.screen import ScreenTask
from app.ocr.screen import ScreenReader


class ModelFailed(RuntimeError):
    """The model call failed in a way that says nothing about the picture, such as a rate limit."""


def propose_task(
    session: Session, reader: ScreenReader, content: bytes, *, org_id: str, actor: str
) -> ScreenTask:
    """DocumentUnreadable, OcrUnavailable or ModelFailed if there is no usable answer."""
    calls: list[ModelCall] = []
    session.rollback()  # no transaction is open during the model call
    try:
        return reader.propose(content, calls.append)
    except (DocumentUnreadable, OcrUnavailable):
        raise
    except Exception:
        if not calls:
            raise  # not the model call
        raise ModelFailed("the model call failed") from None
    finally:
        for call in calls:
            _audit(session, call, org_id, actor)


def _audit(session: Session, call: ModelCall, org_id: str, actor: str) -> None:
    """The same row as the other model calls write. Of a provider's error only the type and the HTTP
    status: some providers quote the model's output in the message."""
    record(
        session,
        actor=actor,
        action="llm.call",
        entity=f"org:{org_id}",
        model=call.model,
        tokens=call.total_tokens,
        cost_usd=call.cost_usd,
        latency_ms=call.latency_ms,
        refs={
            "org_id": org_id,
            "step": "screen_summary",
            **({"provider": call.provider} if call.provider else {}),
            "valid": call.valid,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            **({"error": call.error.partition(":")[0]} if call.error else {}),
        },
    )
    session.commit()
