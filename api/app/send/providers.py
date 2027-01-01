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
    """MAIL_PROVIDER=fake (default), gmail, imap or outlook. To send, the Gmail or Outlook
    token needs the send permission."""
    if settings.mail_provider == "gmail":
        from app.mail.gmail import GmailProvider

        return GmailProvider.from_token(settings, require_send=require_send)
    if settings.mail_provider == "imap":
        from app.mail.imap_smtp import ImapSmtpProvider

        return ImapSmtpProvider(settings.imap_smtp)
    if settings.mail_provider == "outlook":
        from app.mail.outlook import OutlookProvider
        from app.mail.outlook_auth import SEND_PERMISSION, TokenSource

        tokens = TokenSource(settings.outlook_client_id, settings.outlook_token_path)
        if require_send and not tokens.granted(SEND_PERMISSION):
            raise RuntimeError("The Outlook token may not send; run `python -m app.cli.outlook_auth` again")
        return OutlookProvider(tokens)
    return _fake()


def check_send_login(settings: Settings, provider: MailProvider) -> None:
    """For a process that sends by itself: fail at the start, not at the first send. Gmail and Outlook
    tokens say what they may do, and `make_provider` has checked that; SMTP only says so at a login."""
    if settings.mail_provider == "imap":
        provider.check_send_login()
