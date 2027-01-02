"""One email through Resend's HTTP API (task 2.15, ADR 0045).

As in `app.push.client`, httpx's transport is used without its client, which would log each address,
and follow redirects, proxies and .netrc. The key and the recipient are never logged, put in an error
or shown by `repr`. Of an answer's body only an error's name is looked at, and only if it is one of
two that change what happens next.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable

import httpx

from app.config import NoticeSettings
from app.domain.notices import TOTAL_TIMEOUT_S, Email, NoticeError, NoticeResult
from app.domain.queue import RETRY_AFTER_CAP_S
from app.send.deadline import DeadlineExceeded, call_with_deadline

URL = "https://api.resend.com/emails"
MAX_ANSWER_BYTES = 4096
_NAMES = {
    (429, "daily_quota_exceeded"): NoticeError.QUOTA,
    (429, "monthly_quota_exceeded"): NoticeError.QUOTA,
    (409, "invalid_idempotent_request"): NoticeError.SENT_BEFORE,
}


class ResendClient:
    def __init__(
        self,
        settings: NoticeSettings,
        *,
        url: str = URL,
        timeout_s: float = TOTAL_TIMEOUT_S,
        transport: Callable[[], httpx.BaseTransport] = httpx.HTTPTransport,
    ) -> None:
        self._key = settings.api_key
        self._sender = settings.sender
        self._url = url
        self._timeout_s = timeout_s
        self._transport = transport

    def __repr__(self) -> str:
        return "ResendClient(<hidden>)"

    def deliver(self, notice_id: uuid.UUID, member_address: str, email: Email) -> NoticeResult:
        """Make one attempt. Raises nothing but a crash. The idempotency key is the notice's id, so
        an attempt after one that got no answer does not send a second email."""
        body = {
            "from": self._sender,
            "to": [member_address],
            "subject": email.subject,
            "text": email.text,
            "html": email.html,
        }
        try:
            return call_with_deadline(
                lambda: self._post(notice_id, json.dumps(body).encode()),
                self._timeout_s,
                f"notice:{notice_id}",
            )
        except (DeadlineExceeded, httpx.TimeoutException):
            return NoticeResult(error=NoticeError.TIMEOUT)
        except httpx.ConnectError:
            return NoticeResult(error=NoticeError.CONNECT_FAILED)
        except httpx.HTTPError:
            return NoticeResult(error=NoticeError.NETWORK_ERROR)
        except Exception:  # its words could hold the key or the address
            return NoticeResult(error=NoticeError.UNEXPECTED)

    def _post(self, notice_id: uuid.UUID, body: bytes) -> NoticeResult:
        request = httpx.Request(
            "POST",
            self._url,
            content=body,
            headers={
                "authorization": f"Bearer {self._key}",
                "content-type": "application/json",
                "idempotency-key": f"notice/{notice_id}",
                "user-agent": "ai-inbox-notices/1",
            },
            extensions={"timeout": httpx.Timeout(self._timeout_s).as_dict()},
        )
        with self._transport() as transport:
            response = transport.handle_request(request)
            try:
                status = response.status_code
                error = _NAMES.get((status, _name(response))) if status in (409, 429) else None
                return NoticeResult(
                    http_status=status,
                    error=error,
                    retry_after_s=min(_number(response, "retry-after") or 0, RETRY_AFTER_CAP_S),
                    used_today=_number(response, "x-resend-daily-quota"),
                )
            finally:
                response.close()


def _number(response: httpx.Response, header: str) -> int | None:
    value = response.headers.get(header, "")
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else None


def _name(response: httpx.Response) -> str | None:
    """The error's name in a short JSON answer, else None."""
    data = b""
    for chunk in response.iter_raw():
        data += chunk
        if len(data) > MAX_ANSWER_BYTES:
            return None
    try:
        name = json.loads(data)["name"]
    except (ValueError, KeyError, TypeError):
        return None
    return name if isinstance(name, str) else None
