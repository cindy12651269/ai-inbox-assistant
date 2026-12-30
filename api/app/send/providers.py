"""Build the configured MailProvider, for the send layer and the commands. The API reaches providers
only through here."""

from __future__ import annotations

from functools import lru_cache

from app.config import Settings
from app.domain.mail import MailProvider
from app.mail.fake import FakeMailProvider


@lru_cache(maxsize=1)
def _fake() -> FakeMailProvider:
    # One in-memory outbox per process, so `find_sent` sees what this process sent.
    return FakeMailProvider()


def make_provider(settings: Settings, *, require_send: bool = True) -> MailProvider:
    """MAIL_PROVIDER=fake (default), gmail or imap. To send, Gmail needs a token granted
    gmail.send."""
    if settings.mail_provider == "gmail":
        from app.mail.gmail import GmailProvider

        return GmailProvider.from_token(settings, require_send=require_send)
    if settings.mail_provider == "imap":
        from app.mail.imap_smtp import ImapSmtpProvider

        return ImapSmtpProvider(settings.imap_smtp)
    return _fake()
