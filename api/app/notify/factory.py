"""The notifier chosen by the environment: Slack when SLACK_WEBHOOK_URL is set, otherwise none."""

from __future__ import annotations

from app.config import Settings
from app.domain.notify import Notifier
from app.notify.slack import SlackNotifier


def make_notifier(settings: Settings) -> Notifier | None:
    return SlackNotifier(settings.slack_webhook_url) if settings.slack_webhook_url else None
