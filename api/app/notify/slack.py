"""Slack incoming webhook (task 1.9, ADR 0022).

The webhook URL is a secret: it is read from SLACK_WEBHOOK_URL, never logged, never put in an error
or an audit row, and this object's repr hides it. Only https://hooks.slack.com/services/... is
accepted, so a typo or a hostile setting cannot point the app at another host.
"""

from __future__ import annotations

import logging

import httpx

from app.domain.notify import NotifyError, valid_webhook_url

TIMEOUT_S = 5.0


class _DropWebhookRecords(logging.Filter):
    """httpx logs every request line at INFO, URL included. The webhook URL is the secret."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "hooks.slack.com" not in record.getMessage()


_httpx_logger = logging.getLogger("httpx")
if not any(isinstance(f, _DropWebhookRecords) for f in _httpx_logger.filters):
    _httpx_logger.addFilter(_DropWebhookRecords())


class SlackNotifier:
    channel = "slack"

    def __init__(self, webhook_url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        if not valid_webhook_url(webhook_url):
            raise ValueError("the Slack webhook must be an https://hooks.slack.com/services/... URL")
        self._url = webhook_url
        # No redirects: a webhook that answers with one is not the one we configured.
        self._client = httpx.Client(timeout=TIMEOUT_S, transport=transport, follow_redirects=False)

    def __repr__(self) -> str:
        return "SlackNotifier(webhook_url=<hidden>)"

    def post(self, text: str) -> int | None:
        try:
            response = self._client.post(self._url, json={"text": text})
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise NotifyError("connect_failed") from None  # nothing was sent
        except httpx.HTTPError as exc:
            # The request may have been sent: type name only, never the message (it holds the URL).
            raise NotifyError(type(exc).__name__, delivered_unknown=True) from None
        if response.status_code != 200:
            raise NotifyError("http_status", status=response.status_code)
        return response.status_code
