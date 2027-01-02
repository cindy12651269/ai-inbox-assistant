"""One signed POST to the customer's webhook (task 2.10, ADR 0042).

The address and the secret come from the settings and are never logged, put in an error or shown by
`repr`. httpx's transport is used without its client: the client logs the full address of every
request, and would follow proxies, .netrc and cookies. So a redirect is an answer like any other.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable

import httpx

from app.config import ExtractionWebhook
from app.domain.extraction_push import TOTAL_TIMEOUT_S, PushError, PushResult, signed_headers, signing_key
from app.send.deadline import DeadlineExceeded, call_with_deadline


class WebhookClient:
    def __init__(
        self,
        webhook: ExtractionWebhook,
        *,
        timeout_s: float = TOTAL_TIMEOUT_S,
        transport: Callable[[], httpx.BaseTransport] = httpx.HTTPTransport,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._url = webhook.url
        self._key = signing_key(webhook.secret)
        self._timeout_s = timeout_s
        self._transport = transport
        self._clock = clock

    def __repr__(self) -> str:
        return "WebhookClient(<hidden>)"

    def deliver(self, event_id: uuid.UUID, body: bytes) -> PushResult:
        """Make one attempt. Raises nothing but a crash; the answer's body is never read."""
        headers = signed_headers(self._key, str(event_id), int(self._clock()), body)
        # httpx limits each step; the deadline limits the whole, name lookup included. Past it the call
        # may still get through, which the receiver sees as a repeated event id.
        try:
            status = call_with_deadline(
                lambda: self._post(headers, body), self._timeout_s, f"push:{event_id}"
            )
        except (DeadlineExceeded, httpx.TimeoutException):
            return PushResult(error=PushError.TIMEOUT)
        except httpx.ConnectError:
            return PushResult(error=PushError.CONNECT_FAILED)
        except httpx.HTTPError:
            return PushResult(error=PushError.NETWORK_ERROR)
        except Exception:  # its words could hold the address
            return PushResult(error=PushError.UNEXPECTED)
        return PushResult(http_status=status)

    def _post(self, headers: dict[str, str], body: bytes) -> int:
        request = httpx.Request(
            "POST",
            self._url,
            content=body,
            headers={"content-type": "application/json", "user-agent": "ai-inbox-webhook/1", **headers},
            extensions={"timeout": httpx.Timeout(self._timeout_s).as_dict()},
        )
        with self._transport() as transport:
            response = transport.handle_request(request)
            response.close()  # unread
            return response.status_code
