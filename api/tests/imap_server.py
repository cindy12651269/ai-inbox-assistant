"""An in-memory IMAP and SMTP server, with just the calls `ImapSmtpProvider` makes."""

from __future__ import annotations

import email
import email.policy
import re
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from app.config import ImapSmtpSettings
from app.mail.imap_smtp import ImapSmtpProvider

SETTINGS = ImapSmtpSettings(
    imap_host="imap.example.com",
    imap_port=993,
    imap_user="owner@example.com",
    imap_password="imap-secret-password",
    imap_sent_folder=None,
    smtp_host="smtp.example.com",
    smtp_port=465,
    smtp_user="owner@example.com",
    smtp_password="smtp-secret-password",
    smtp_from="owner@example.com",
)


class MailServer:
    def __init__(self) -> None:
        self.folders: dict[str, list[tuple[int, datetime, bytes]]] = {"INBOX": [], '"Sent Items"': []}
        self.uidvalidity = 7
        self.now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
        self.saves_sent_itself = False
        self.append_fails = False
        self.sent: list[bytes] = []
        self.sizes: dict[int, int] = {}  # a claimed RFC822.SIZE by uid
        self.commands: list[str] = []
        # SMTP answers; an exception is raised at that step.
        self.login_reply: Exception | None = None
        self.mail_reply: object = (250, b"ok")
        self.rcpt_reply: object = (250, b"ok")
        self.data_reply: object = (250, b"queued")
        self.quit_reply: Exception | None = None

    def provider(self, settings: ImapSmtpSettings = SETTINGS) -> ImapSmtpProvider:
        return ImapSmtpProvider(settings, imap=lambda h, p: _Imap(self), smtp=lambda h, p: _Smtp(self))

    def add(self, folder: str, raw: bytes, at: datetime) -> int:
        uid = sum(len(m) for m in self.folders.values()) + 1
        self.folders[folder].append((uid, at, raw))
        return uid

    def deliver(self, sender, subject, body, at, *, thread=None, message_id=None, attachment=None) -> int:
        if not self.folders["INBOX"] and not self.folders['"Sent Items"']:
            self.add("INBOX", b"Subject: ancient\r\n\r\nold", datetime(2020, 1, 1, tzinfo=UTC))
        message = EmailMessage()
        message["From"], message["Subject"] = sender, subject
        message["Date"] = format_datetime(at)
        if message_id != "":
            message["Message-ID"] = message_id or make_msgid(domain="example.com")
        if thread:
            message["References"] = thread
        message.set_content(body)
        if attachment:
            name, content = attachment
            message.add_attachment(content, maintype="application", subtype="pdf", filename=name)
        return self.add("INBOX", message.as_bytes(policy=email.policy.SMTP), at)


class _Imap:
    def __init__(self, server: MailServer) -> None:
        self.server = server
        self.folder = "INBOX"

    def login(self, user, password):
        return "OK", [b""]

    def logout(self):
        return "BYE", [b""]

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Sent Items"']

    def select(self, folder, readonly=False):
        assert readonly
        self.folder = folder
        return "OK", [b"1"]

    def response(self, name):
        return name, [str(self.server.uidvalidity).encode()]

    def _messages(self):
        return self.server.folders[self.folder]

    def uid(self, command, *args):
        self.server.commands.append(f"{command} {args}")
        if command == "SEARCH":
            return "OK", [" ".join(str(uid) for uid, _at, raw in self._search(args[1:])).encode()]
        uid, items = int(args[0]), args[1]
        found = [m for m in self._messages() if m[0] == uid]
        if not found:
            return "OK", [None]
        _uid, at, raw = found[0]
        if "INTERNALDATE" in items:
            size = self.server.sizes.get(uid, len(raw))
            date = at.strftime("%d-%b-%Y %H:%M:%S +0000")
            return "OK", [f'1 (UID {uid} INTERNALDATE "{date}" RFC822.SIZE {size})'.encode()]
        assert items.startswith("(BODY.PEEK[")
        data = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n" if "HEADER" in items else raw
        return "OK", [(b"1 (BODY[] {%d}" % len(data), data), b")"]

    def _search(self, criteria):
        found = self._messages()
        if "SINCE" in criteria:
            day = datetime.strptime(criteria[criteria.index("SINCE") + 1], "%d-%b-%Y").date()
            found = [m for m in found if m[1].date() >= day]
        wanted = [
            (criteria[i + 1], criteria[i + 2].strip('"')) for i, c in enumerate(criteria) if c == "HEADER"
        ]
        if not wanted:
            return found

        def matches(raw: bytes) -> bool:
            headers = email.message_from_bytes(raw, policy=email.policy.default)
            return any(value in str(headers.get(name, "")) for name, value in wanted)

        return [m for m in found if matches(m[2])]

    def append(self, folder, flags, date, raw):
        if self.server.append_fails:
            return "NO", [b"quota"]
        assert re.match(r'".+"$', date)
        self.server.add(folder, raw, self.server.now)
        return "OK", [b""]


def _answer(reply):
    if isinstance(reply, Exception):
        raise reply
    return reply


class _Smtp:
    def __init__(self, server: MailServer) -> None:
        self.server = server

    def login(self, user, password):
        _answer(self.server.login_reply)

    def mail(self, sender):
        return _answer(self.server.mail_reply)

    def rcpt(self, recipient):
        return _answer(self.server.rcpt_reply)

    def data(self, raw):
        reply = _answer(self.server.data_reply)
        if reply[0] == 250:
            self.server.sent.append(raw)
            if self.server.saves_sent_itself:
                self.server.add('"Sent Items"', raw, self.server.now)
        return reply

    def quit(self):
        _answer(self.server.quit_reply)


DISCONNECTED = smtplib.SMTPServerDisconnected("connection lost")
