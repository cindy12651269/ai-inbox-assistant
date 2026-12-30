"""One contract every MailProvider passes. Each harness wraps a provider around an in-memory mailbox
it controls: no network, no account. A new provider adds a harness to `HARNESSES`."""

from __future__ import annotations

import base64
import email
import email.policy
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.domain.mail import InboundAttachment, InboundMessage, OutboundMessage, SendRejected
from app.domain.mailbox import require_mailbox
from app.mail.fake import FakeMailProvider
from app.mail.gmail import GmailProvider
from tests.graph_server import Graph
from tests.imap_server import MailServer

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
SINCE = NOW - timedelta(days=1)
OURS = OutboundMessage(
    to="customer@example.com",
    subject="Re: Opening hours",
    body="We open at nine.",
    thread_id="thread-1",
    message_id="<draft-1@ai-inbox.invalid>",
)


class FakeHarness:
    thread_id = "thread-1"
    ids = ("new",)

    def __init__(self) -> None:
        self.provider = FakeMailProvider(messages=[], clock=lambda: NOW)

    def deliver(self, provider_id: str, at: datetime) -> None:
        file = InboundAttachment("a.pdf", "application/pdf", load=lambda: b"%PDF-1")
        self.provider.messages.append(
            InboundMessage(
                provider_id, "thread-1", "customer@example.com", "Opening hours", "Hello", at, (file,)
            )
        )

    def refuse(self) -> None:
        self.provider.fail_next = "rejected"

    def time_out(self) -> None:
        self.provider.fail_next = "timeout_after_send"


class _Call:
    def __init__(self, result) -> None:
        self._result = result

    def execute(self):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.resp = type("Resp", (), {"status": status})()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


class _GmailService:
    """The parts of the Gmail API the provider calls, over a list of raw messages."""

    def __init__(self) -> None:
        self.mail: list[dict] = []
        self.failure: Exception | None = None

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        service = self

        class Attachments:
            def get(self, *, userId, messageId, id):  # noqa: N803
                return _Call({"data": _b64(b"%PDF-1")} if service else {})

        return Attachments()

    def threads(self):
        service = self

        class Threads:
            def get(self, *, userId, id, format):  # noqa: N803
                return _Call({"messages": [m for m in service.mail if m["threadId"] == id]})

        return Threads()

    def getProfile(self, *, userId):  # noqa: N802, N803
        return _Call({"emailAddress": "owner@example.com"})

    def list(self, *, userId, q, pageToken=None):  # noqa: N803
        found = self.mail
        if match := re.search(r"rfc822msgid:(\S+)", q):
            found = [m for m in found if m["messageId"] == f"<{match.group(1)}>"]
        if match := re.search(r"after:(\d+)", q):
            found = [m for m in found if int(m["internalDate"]) > int(match.group(1)) * 1000]
        if "-in:sent" in q:
            found = [m for m in found if "SENT" not in m["labelIds"]]
        elif "in:sent" in q:
            found = [m for m in found if "SENT" in m["labelIds"]]
        return _Call({"messages": [{"id": m["id"]} for m in found]})

    def get(self, *, userId, id, format):  # noqa: N803
        return _Call(next(m for m in self.mail if m["id"] == id))

    def add(self, msg_id, thread_id, headers, body, at, labels, parts=()):
        text = {"mimeType": "text/plain", "body": {"data": _b64(body.encode())}}
        self.mail.append(
            {
                "id": msg_id,
                "threadId": thread_id,
                "labelIds": labels,
                "messageId": headers.get("Message-ID"),
                "internalDate": str(int(at.timestamp() * 1000)),
                "payload": {
                    "mimeType": "multipart/mixed",
                    "headers": [{"name": k, "value": v} for k, v in headers.items()],
                    "parts": [text, *parts],
                },
            }
        )

    def send(self, *, userId, body):  # noqa: N803
        if isinstance(self.failure, _HttpError):
            return _Call(self.failure)
        raw = base64.urlsafe_b64decode(body["raw"])
        sent = email.message_from_bytes(raw, policy=email.policy.default)
        msg_id = f"g-sent-{len(self.mail) + 1}"
        headers = {k: str(v) for k, v in sent.items()}
        self.add(msg_id, body["threadId"], headers, sent.get_content(), NOW, ["SENT"])
        return _Call(self.failure or {"id": msg_id})


class GmailHarness:
    thread_id = "thread-1"
    ids = ("new",)

    def __init__(self) -> None:
        self.service = _GmailService()
        self.provider = GmailProvider(self.service)

    def deliver(self, provider_id: str, at: datetime) -> None:
        file = {"filename": "a.pdf", "mimeType": "application/pdf", "body": {"attachmentId": "a1"}}
        headers = {"From": "customer@example.com", "Subject": "Opening hours"}
        self.service.add(provider_id, "thread-1", headers, "Hello", at, ["INBOX"], (file,))

    def refuse(self) -> None:
        self.service.failure = _HttpError(400)

    def time_out(self) -> None:
        self.service.failure = TimeoutError("timed out")


class ImapHarness:
    thread_id = "<thread-1@example.com>"
    ids = ("7.3",)  # UIDVALIDITY.UID, after the two older messages

    def __init__(self) -> None:
        self.server = MailServer()
        self.provider = self.server.provider()

    def deliver(self, provider_id: str, at: datetime) -> None:
        self.server.deliver(
            "customer@example.com",
            "Opening hours",
            "Hello",
            at,
            thread="<thread-1@example.com>",
            attachment=("a.pdf", b"%PDF-1"),
        )

    def refuse(self) -> None:
        self.server.data_reply = (550, b"no")

    def time_out(self) -> None:
        self.server.data_reply = TimeoutError("timed out")


class OutlookHarness:
    thread_id = "conversation-1"
    ids = ("new",)

    def __init__(self) -> None:
        self.graph = Graph(NOW)
        self.provider = self.graph.provider()

    def deliver(self, provider_id: str, at: datetime) -> None:
        self.graph.deliver(
            provider_id,
            at,
            sender="customer@example.com",
            subject="Opening hours",
            body="Hello",
            conversation="conversation-1",
            attachment=("a.pdf", b"%PDF-1"),
        )

    def refuse(self) -> None:
        self.graph.fail["send"] = 400

    def time_out(self) -> None:
        self.graph.fail["send"] = httpx.ReadTimeout("timed out")


HARNESSES = [FakeHarness, GmailHarness, ImapHarness, OutlookHarness]


@pytest.fixture(params=HARNESSES, ids=lambda h: h.__name__)
def box(request):
    return request.param()


def test_it_names_its_mailbox_and_keeps_the_name(box):
    mailbox = require_mailbox(box.provider.mailbox)
    assert box.provider.mailbox == mailbox and box.provider.name


def test_fetch_gives_new_mail_with_stable_ids_and_lazy_attachments(box):
    box.deliver("old", SINCE - timedelta(days=1))
    box.deliver("new", NOW)
    [first] = box.provider.fetch_new(SINCE)
    [again] = box.provider.fetch_new(SINCE)
    assert first.provider_id == again.provider_id == box.ids[0] and first.thread_id == box.thread_id
    assert (first.sender, first.subject, first.body) == ("customer@example.com", "Opening hours", "Hello")
    [attachment] = first.attachments
    assert attachment.filename == "a.pdf" and attachment.load() == b"%PDF-1"


def test_a_sent_message_is_found_again(box):
    assert box.provider.find_sent(OURS.message_id) is None
    box.deliver("new", NOW - timedelta(hours=1))
    [original] = box.provider.fetch_new(SINCE)
    ours = replace(OURS, thread_id=box.thread_id, in_reply_to_provider_id=original.provider_id)
    sent_id = box.provider.send(ours)
    assert box.provider.find_sent(OURS.message_id) == sent_id
    [listed] = box.provider.list_sent_in_thread(box.thread_id, SINCE)
    assert listed.provider_id == sent_id and listed.recipients == {OURS.to}
    assert listed.body.strip() == OURS.body and listed.subject == OURS.subject
    assert [m.provider_id for m in box.provider.fetch_new(SINCE)] == [original.provider_id]  # not ours


def _answerable(box) -> OutboundMessage:
    """OURS as an answer to a message that is in the mailbox."""
    box.deliver("new", NOW - timedelta(hours=1))
    [original] = box.provider.fetch_new(SINCE)
    return replace(OURS, thread_id=box.thread_id, in_reply_to_provider_id=original.provider_id)


def test_a_definite_refusal_is_send_rejected_and_nothing_left(box):
    ours = _answerable(box)
    box.refuse()
    with pytest.raises(SendRejected):
        box.provider.send(ours)
    assert box.provider.find_sent(OURS.message_id) is None


def test_an_unclear_failure_is_not_send_rejected(box):
    ours = _answerable(box)
    box.time_out()
    with pytest.raises(Exception) as caught:
        box.provider.send(ours)
    assert not isinstance(caught.value, SendRejected)
