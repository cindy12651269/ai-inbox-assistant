"""Any mailbox that speaks IMAP and SMTP (task 2.7, ADR 0032). Standard library only.

TLS is always verified and there is no setting to turn that off: IMAP over TLS, and SMTP over TLS
(port 465) or STARTTLS (any other port). Each operation opens its own connection.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import logging
import re
import smtplib
import ssl
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, parseaddr, parsedate_to_datetime
from typing import Any

from app.domain.mail import (
    InboundAttachment,
    InboundMessage,
    OutboundMessage,
    SendRejected,
    SentCandidate,
    limit_body,
)
from app.domain.mailbox import mailbox_id
from app.mail.text import html_to_text

log = logging.getLogger(__name__)

TIMEOUT_S = 60  # per socket operation; the send layer adds an overall deadline
MAX_MESSAGE_BYTES = 25_000_000
MAX_ID = 255
MAX_MESSAGE_ID = 512
TOO_LARGE_NOTE = "[This message is larger than 25 MB. Its text and attachments were not downloaded.]"
UNREADABLE_NOTE = "[This message could not be read completely.]"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MSG_ID = re.compile(r"<[^<>\s]+>")


class ImapError(Exception):
    """The IMAP server answered something other than OK."""


def tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()  # certificate and host name are both checked


def open_imap(host: str, port: int) -> imaplib.IMAP4:
    return imaplib.IMAP4_SSL(host, port, ssl_context=tls_context(), timeout=TIMEOUT_S)


def open_smtp(host: str, port: int) -> smtplib.SMTP:
    """A connection that is already encrypted. `starttls` fails if the server does not offer it."""
    if port == 465:
        return smtplib.SMTP_SSL(host, port, context=tls_context(), timeout=TIMEOUT_S)
    smtp = smtplib.SMTP(host, port, timeout=TIMEOUT_S)
    try:
        smtp.starttls(context=tls_context())
    except BaseException:
        smtp.close()
        raise
    return smtp


def _ok(answer: tuple[str, list[Any]]) -> list[Any]:
    status, data = answer
    if status != "OK":
        raise ImapError(f"IMAP answered {status}")
    return data


def _quoted(value: str) -> str:
    """An IMAP quoted string. Refused rather than escaped if it could end the command."""
    if "\r" in value or "\n" in value or "\x00" in value or not value.isascii():
        raise ImapError("a value cannot be sent in an IMAP command")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _imap_date(at: datetime) -> str:
    return f"{at.day:02d}-{_MONTHS[at.month - 1]}-{at.year}"  # never the locale's month names


def _header(message: EmailMessage, name: str) -> str:
    """A header as text; "" if it is missing or too broken to decode."""
    try:
        return str(message.get(name, "")).replace("\x00", "").strip()
    except Exception:
        return ""


def _text_of(part: EmailMessage) -> str:
    try:
        return part.get_content()
    except Exception:  # an unknown charset or a broken encoding
        return (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace")


def _body_of(message: EmailMessage) -> str:
    try:
        part = message.get_body(preferencelist=("plain", "html"))
    except Exception:
        return UNREADABLE_NOTE
    if part is None:
        return ""
    text = _text_of(part)
    if not isinstance(text, str):
        return UNREADABLE_NOTE
    return html_to_text(text) if part.get_content_type() == "text/html" else text.strip()


def _attachments_of(message: EmailMessage) -> tuple[InboundAttachment, ...]:
    found = []
    try:
        for part in message.walk():
            filename = None if part.is_multipart() else part.get_filename()
            if not filename:
                continue
            content = part.get_payload(decode=True) or b""
            found.append(
                InboundAttachment(
                    filename=filename.replace("\x00", ""),
                    content_type=part.get_content_type(),
                    load=lambda content=content: content,
                    size=len(content),
                    inline=part.get_content_disposition() == "inline",
                )
            )
    except Exception:
        return tuple(found)  # what could be read; the message itself is still stored
    return tuple(found)


def _fitting_id(value: str) -> str:
    """Kept whole if it fits its column, else its hash: a cut id could merge two threads."""
    return value if len(value) <= MAX_ID else f"sha256:{hashlib.sha256(value.encode()).hexdigest()}"


def thread_id_of(message: EmailMessage, fallback: str) -> str:
    """The first message of the thread: the root in References, else the parent, else itself."""
    for name in ("references", "in-reply-to", "message-id"):
        if found := _MSG_ID.search(_header(message, name)):
            return _fitting_id(found.group(0))
    return fallback


def parse_message(
    raw: bytes, *, provider_id: str, received_at: datetime, too_large: bool = False
) -> InboundMessage:
    """Turn an RFC 5322 message (only its headers when `too_large`) into an InboundMessage."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    sender = _header(message, "from")
    message_id = _header(message, "message-id")
    body = TOO_LARGE_NOTE if too_large else limit_body(_body_of(message).replace("\x00", ""))
    return InboundMessage(
        provider_id=provider_id,
        thread_id=thread_id_of(message, provider_id),
        sender=parseaddr(sender)[1] or sender,
        subject=_header(message, "subject"),
        body=body,
        received_at=received_at,
        attachments=() if too_large else _attachments_of(message),
        rfc_message_id=message_id if 0 < len(message_id) <= MAX_MESSAGE_ID else None,
    )


def build_mime(message: OutboundMessage, *, sender: str) -> bytes:
    mime = EmailMessage()
    mime["From"] = sender
    mime["To"] = message.to
    mime["Subject"] = message.subject
    mime["Date"] = formatdate(usegmt=True)
    if message.message_id:
        mime["Message-ID"] = message.message_id
    if message.in_reply_to:
        mime["In-Reply-To"] = message.in_reply_to
    root = message.thread_id or ""
    references = [r for r in (root, message.references or message.in_reply_to) if r and r.startswith("<")]
    if references:
        # The thread's root too, so that our reply is found under it and the answer keeps it.
        mime["References"] = " ".join(dict.fromkeys(references))
    mime.set_content(message.body)
    return mime.as_bytes(policy=email.policy.SMTP.clone(cte_type="7bit"))


class ImapSmtpProvider:
    """MailProvider over IMAP and SMTP. The factories are replaced in tests."""

    name = "imap"
    # SMTP keeps no copy for us: the one in Sent is saved after the server accepted the message, so
    # after a lost connection there may be none although the message left.
    miss_proves_not_sent = False

    def __init__(
        self,
        config: Any,
        *,
        imap: Callable[[str, int], imaplib.IMAP4] = open_imap,
        smtp: Callable[[str, int], smtplib.SMTP] = open_smtp,
    ) -> None:
        self._config = config
        self._open_imap = imap
        self._open_smtp = smtp

    @property
    def mailbox(self) -> str:
        return mailbox_id(self.name, f"{self._config.imap_host}/{self._config.imap_user}")

    # --- IMAP ----------------------------------------------------------------------------------

    @contextmanager
    def _imap(self) -> Iterator[imaplib.IMAP4]:
        connection = self._open_imap(self._config.imap_host, self._config.imap_port)
        try:
            connection.login(self._config.imap_user, self._config.imap_password)
            yield connection
        finally:
            with suppress(Exception):
                connection.logout()

    def _sent_folder(self, connection: imaplib.IMAP4) -> str | None:
        if self._config.imap_sent_folder:
            return _quoted(self._config.imap_sent_folder)
        for line in _ok(connection.list()):
            if isinstance(line, bytes) and (match := re.match(rb"\(([^)]*)\) (?:\"[^\"]*\"|NIL) (.+)", line)):
                if rb"\sent" in match.group(1).lower():
                    name = match.group(2).decode("ascii", errors="replace").strip()
                    return name if name.startswith('"') else _quoted(name)
        return None

    def _search(self, connection: imaplib.IMAP4, *criteria: str) -> list[str]:
        data = _ok(connection.uid("SEARCH", None, *criteria))
        return data[0].decode().split() if data and data[0] else []

    def _info(self, connection: imaplib.IMAP4, uid: str) -> tuple[datetime, int] | None:
        """(when the server got it, its size), or None if it is gone meanwhile."""
        data = _ok(connection.uid("FETCH", uid, "(INTERNALDATE RFC822.SIZE)"))
        line = data[0] if data else None
        if not isinstance(line, bytes):
            return None
        date = re.search(rb'INTERNALDATE "\s?([^"]+)"', line)
        size = re.search(rb"RFC822\.SIZE (\d+)", line)
        if not date or not size:
            raise ImapError("IMAP did not say when a message arrived or how large it is")
        day, clock, zone = date.group(1).decode().split()
        received = parsedate_to_datetime(f"{day.replace('-', ' ')} {clock} {zone}")
        return received.astimezone(UTC), int(size.group(1))

    def _raw(self, connection: imaplib.IMAP4, uid: str, section: str) -> bytes | None:
        # PEEK: reading must not mark the message as seen.
        data = _ok(connection.uid("FETCH", uid, f"(BODY.PEEK[{section}])"))
        return next((item[1] for item in data if isinstance(item, tuple)), None)

    def _read(self, connection: imaplib.IMAP4, uid: str, validity: str, since: datetime):
        """The message with this UID if it arrived after `since`, else None."""
        info = self._info(connection, uid)
        if info is None or info[0] < since:
            return None
        received_at, size = info
        too_large = size > MAX_MESSAGE_BYTES
        raw = self._raw(connection, uid, "HEADER" if too_large else "")
        if raw is None:
            return None
        provider_id = f"{validity}.{uid}"
        try:
            return parse_message(raw, provider_id=provider_id, received_at=received_at, too_large=too_large)
        except Exception:  # one broken message must not block the others
            log.warning("imap: a message could not be parsed")
            return InboundMessage(provider_id, provider_id, "", "", UNREADABLE_NOTE, received_at)

    def _select(self, connection: imaplib.IMAP4, folder: str) -> str:
        """Open a folder read-only and return its UIDVALIDITY."""
        _ok(connection.select(folder, readonly=True))
        _name, values = connection.response("UIDVALIDITY")
        if not values or not values[0]:
            raise ImapError("IMAP did not give UIDVALIDITY")
        return values[0].decode()

    def fetch_new(
        self, since: datetime, *, stored: Callable[[list[str]], Collection[str]] | None = None
    ) -> list[InboundMessage]:
        """`stored` is asked, once the UIDs are listed, which of their ids we already have: those
        are not downloaded again."""
        since = since.replace(tzinfo=UTC) if since.tzinfo is None else since
        with self._imap() as connection:
            validity = self._select(connection, "INBOX")
            # SINCE compares whole days in the server's zone: ask for a day more, then filter.
            uids = self._search(connection, "SINCE", _imap_date(since - timedelta(days=1)))
            if stored is not None and uids:
                have = stored([f"{validity}.{uid}" for uid in uids])
                uids = [uid for uid in uids if f"{validity}.{uid}" not in have]
            found = (self._read(connection, uid, validity, since) for uid in uids)
            return [m for m in found if m is not None]

    def _find_copy(self, connection: imaplib.IMAP4, folder: str, message_id: str) -> bool:
        self._select(connection, folder)
        for uid in self._search(connection, "HEADER", "Message-ID", _quoted(message_id)):
            raw = self._raw(connection, uid, "HEADER")
            if raw is None:
                continue
            headers = email.message_from_bytes(raw, policy=email.policy.default)
            if _header(headers, "message-id") == message_id:  # SEARCH matches substrings
                return True
        return False

    def find_sent(self, message_id: str) -> str | None:
        """The Message-ID itself is our id for a sent message: SMTP gives none."""
        with self._imap() as connection:
            folder = self._sent_folder(connection)
            if folder is None or not self._find_copy(connection, folder, message_id):
                return None
            return message_id

    def list_sent_in_thread(self, thread_id: str, after: datetime) -> list[SentCandidate]:
        if not (thread_id.startswith("<") and thread_id.isascii()):
            return []  # a thread without a usable root cannot be searched: a person decides
        after = after.replace(tzinfo=UTC) if after.tzinfo is None else after
        out = []
        with self._imap() as connection:
            folder = self._sent_folder(connection)
            if folder is None:
                return []
            self._select(connection, folder)
            root = _quoted(thread_id)
            since = _imap_date(after - timedelta(days=1))
            for uid in self._search(
                connection, "SINCE", since, "OR", "HEADER", "References", root, "HEADER", "In-Reply-To", root
            ):
                info = self._info(connection, uid)
                if info is None or info[0] < after or info[1] > MAX_MESSAGE_BYTES:
                    continue
                raw = self._raw(connection, uid, "")
                if raw is None:
                    continue
                sent = email.message_from_bytes(raw, policy=email.policy.default)
                addresses = getaddresses([_header(sent, n) for n in ("to", "cc", "bcc") if sent.get(n)])
                recipients = frozenset(a.lower() for _n, a in addresses if a)
                message_id = _header(sent, "message-id") or f"uid:{uid}"
                out.append(
                    SentCandidate(message_id, _header(sent, "subject"), recipients, _body_of(sent), info[0])
                )
        return out

    # --- SMTP ----------------------------------------------------------------------------------

    def check_send_login(self) -> None:
        """Log in to the SMTP server and leave: no sender, no recipient, no message. Raises a
        RuntimeError in our own words, which name neither the account nor what the server said."""
        config = self._config
        try:
            smtp = self._open_smtp(config.smtp_host, config.smtp_port)
        except Exception as exc:
            raise RuntimeError(
                f"the SMTP server could not be reached safely ({type(exc).__name__}); check SMTP_HOST and"
                " SMTP_PORT"
            ) from None
        try:
            smtp.login(config.smtp_user, config.smtp_password)
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError(
                "the SMTP server refused the login; check SMTP_USER and SMTP_PASSWORD (or the IMAP ones,"
                " if those are not set)"
            ) from None
        except Exception as exc:
            raise RuntimeError(f"the SMTP login did not work ({type(exc).__name__})") from None
        finally:
            with suppress(Exception):
                smtp.quit()

    def send(self, message: OutboundMessage) -> str:
        """Only the send layer may call this. SendRejected only when the server certainly did not
        accept the message; anything unclear propagates as another exception."""
        config = self._config
        try:
            raw = build_mime(message, sender=config.smtp_from)
            smtp = self._open_smtp(config.smtp_host, config.smtp_port)
        except Exception as exc:
            raise SendRejected(f"smtp: nothing was sent ({type(exc).__name__})") from exc
        try:
            self._envelope(smtp, parseaddr(message.to)[1])
            self._data(smtp, raw)
        finally:
            with suppress(Exception):
                smtp.quit()  # after a 250 a failure here changes nothing
        self._save_copy(message.message_id, raw)
        return message.message_id or ""

    def _envelope(self, smtp: smtplib.SMTP, recipient: str) -> None:
        """Login and the envelope. The message itself has not been offered yet."""
        config = self._config
        try:
            smtp.login(config.smtp_user, config.smtp_password)
            code, _ = smtp.mail(parseaddr(config.smtp_from)[1])
            if code != 250:
                raise SendRejected(f"smtp refused the sender: {code}")
            code, _ = smtp.rcpt(recipient)
            if code not in (250, 251):
                raise SendRejected(f"smtp refused the recipient: {code}")
        except SendRejected:
            raise
        except Exception as exc:
            raise SendRejected(f"smtp: nothing was sent ({type(exc).__name__})") from exc

    def _data(self, smtp: smtplib.SMTP, raw: bytes) -> None:
        try:
            code, _ = smtp.data(raw)
        except smtplib.SMTPDataError as exc:  # DATA was not answered 354: the body never left
            raise SendRejected(f"smtp refused DATA: {exc.smtp_code}") from exc
        if code == 250:
            return
        if 400 <= code < 600:
            raise SendRejected(f"smtp refused the message: {code}")
        raise smtplib.SMTPException(f"smtp gave an unclear answer: {code}")

    def _save_copy(self, message_id: str | None, raw: bytes) -> None:
        """Put the sent message in Sent unless the server did so itself. The message has left, so
        nothing here may turn that into an error."""
        try:
            with self._imap() as connection:
                folder = self._sent_folder(connection)
                if folder is None:
                    log.warning("imap: no Sent folder; set IMAP_SENT_FOLDER")
                    return
                if message_id and self._find_copy(connection, folder, message_id):
                    return
                _ok(connection.append(folder, "\\Seen", imaplib.Time2Internaldate(datetime.now(UTC)), raw))
        except Exception as exc:
            log.warning("imap: the sent copy was not saved (%s)", type(exc).__name__)
