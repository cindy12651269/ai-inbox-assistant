"""How a failed model call is recorded (#71)."""

from __future__ import annotations

from app.domain.pii import mask_for_log

ERROR_TEXT_MAX = 200


def error_detail(exc: BaseException) -> str:
    """What to record about a failed model call: the exception type, and for an HTTP error the status
    and the first 200 characters of the provider's message, masked (#71). The message is the provider's
    own words about the request, not the document, but it is masked and cut anyway. Any other
    exception is the type only: its message could quote the document."""
    import httpx
    import openai

    name = type(exc).__name__
    try:
        if isinstance(exc, openai.APIStatusError):
            status, message = exc.status_code, str(exc.message)
        elif isinstance(exc, httpx.HTTPStatusError):
            status, message = exc.response.status_code, exc.response.text
        else:
            return name
    except Exception:  # an unreadable body: the status alone is still worth recording
        return name
    return f"{name} {status}: {mask_for_log(message, ERROR_TEXT_MAX)}"[:300]
