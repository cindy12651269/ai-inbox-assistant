"""GmailProvider tests: synthetic Gmail API JSON and a stub service. No Google libraries, no network."""

import base64
import email
from datetime import UTC, datetime

from app.domain.mail import OutboundMessage
from app.mail.gmail import GmailProvider, build_raw_message, parse_gmail_message


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _raw(payload: dict, *, msg_id: str = "m1", thread_id: str = "t1", snippet: str = "") -> dict:
    return {
        "id": msg_id,
        "threadId": thread_id,
        "internalDate": "1764583200000",  # 2025-12-01T10:00:00Z
        "snippet": snippet,
        "payload": payload,
    }


HEADERS = [
    {"name": "From", "value": "Maria Lopez <maria.lopez@example.com>"},
    {"name": "Subject", "value": "Quote please"},
]


def test_parse_plain():
    msg = parse_gmail_message(
        _raw({"mimeType": "text/plain", "headers": HEADERS, "body": {"data": _b64("Hello there\n")}})
    )
    assert msg.provider_id == "m1" and msg.thread_id == "t1"
    assert msg.sender == "maria.lopez@example.com"
    assert msg.subject == "Quote please"
    assert msg.body == "Hello there"
    assert msg.received_at == datetime(2025, 12, 1, 10, 0, tzinfo=UTC)
    assert msg.attachments == ()


def test_parse_multipart_prefers_plain_and_lists_attachments():
    payload = {
        "mimeType": "multipart/mixed",
        "headers": HEADERS,
        "parts": [
            {
                "mimeType": "multipart/alternative",
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": _b64("plain body")}},
                    {"mimeType": "text/html", "body": {"data": _b64("<p>html body</p>")}},
                ],
            },
            {"mimeType": "application/pdf", "filename": "INV-1.pdf", "body": {"attachmentId": "a1"}},
        ],
    }
    msg = parse_gmail_message(_raw(payload))
    assert msg.body == "plain body"
    assert msg.attachments == ("INV-1.pdf",)


def test_parse_html_only_strips_tags():
    html = "<style>p{}</style><p>Hi &amp; welcome</p><br><b>Bold</b>"
    payload = {"mimeType": "text/html", "headers": HEADERS, "body": {"data": _b64(html)}}
    assert parse_gmail_message(_raw(payload)).body == "Hi & welcome\n\nBold"


def test_parse_missing_subject_and_body_uses_snippet():
    payload = {"mimeType": "text/plain", "headers": [{"name": "From", "value": "a@example.org"}], "body": {}}
    msg = parse_gmail_message(_raw(payload, snippet="short"))
    assert msg.subject == ""
    assert msg.body == "short"
    assert msg.sender == "a@example.org"


# --- stub Gmail service ---------------------------------------------------------------------


class _Call:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class _StubAttachments:
    def __init__(self, owner):
        self._owner = owner

    def get(self, *, userId, messageId, id):
        self._owner.attachment_calls.append({"userId": userId, "messageId": messageId, "id": id})
        return _Call({"data": self._owner.attachment_data[(messageId, id)]})


class _StubMessages:
    def __init__(self, pages, raws, attachment_data=None):
        self.pages = pages
        self.raws = raws
        self.attachment_data = attachment_data or {}
        self.list_calls: list[dict] = []
        self.attachment_calls: list[dict] = []
        self.sent: list[dict] = []

    def attachments(self):
        return _StubAttachments(self)

    def list(self, **kw):
        self.list_calls.append(kw)
        return _Call(self.pages[len(self.list_calls) - 1])

    def get(self, *, userId, id, format):
        assert format == "full"
        return _Call(self.raws[id])

    def send(self, *, userId, body):
        self.sent.append(body)
        return _Call({"id": "sent-1"})


class _StubService:
    def __init__(self, messages):
        self._messages = messages

    def users(self):
        return self

    def messages(self):
        return self._messages


def _plain(msg_id: str) -> dict:
    payload = {"mimeType": "text/plain", "headers": HEADERS, "body": {"data": _b64(f"body {msg_id}")}}
    return _raw(payload, msg_id=msg_id, thread_id=f"t-{msg_id}")


def test_fetch_new_paginates_and_queries_after():
    pages = [
        {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "p2"},
        {"messages": [{"id": "c"}]},
    ]
    stub = _StubMessages(pages, {i: _plain(i) for i in "abc"})
    since = datetime(2026, 11, 1, tzinfo=UTC)

    msgs = GmailProvider(_StubService(stub)).fetch_new(since)

    assert [m.provider_id for m in msgs] == ["a", "b", "c"]
    assert len(stub.list_calls) == 2
    assert stub.list_calls[0]["q"].startswith(f"after:{int(since.timestamp())}")
    assert stub.list_calls[0]["pageToken"] is None
    assert stub.list_calls[1]["pageToken"] == "p2"


def test_fetch_new_empty_inbox():
    stub = _StubMessages([{}], {})
    assert GmailProvider(_StubService(stub)).fetch_new(datetime(2026, 11, 1)) == []


def test_send_builds_raw_mime_with_thread():
    stub = _StubMessages([], {})
    out = OutboundMessage(
        to="kim.n@example.com", subject="Re: slots", body="Tuesday 10:00", in_reply_to="<x@y>"
    )

    msg_id = GmailProvider(_StubService(stub)).send(out, thread_id="t-9")

    assert msg_id == "sent-1"
    body = stub.sent[0]
    assert body["threadId"] == "t-9"
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert parsed["To"] == "kim.n@example.com"
    assert parsed["Subject"] == "Re: slots"
    assert parsed["In-Reply-To"] == "<x@y>"
    assert parsed.get_payload().strip() == "Tuesday 10:00"


def test_build_raw_message_without_reply_headers():
    raw = build_raw_message(OutboundMessage(to="a@example.com", subject="S", body="B"))
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert parsed["In-Reply-To"] is None


def test_module_import_does_not_load_google_libs():
    import sys

    assert not any(name.startswith(("googleapiclient", "google_auth_oauthlib")) for name in sys.modules)


def test_parse_fetches_attachment_referenced_body():
    long_text = "line of a long email\n" * 5000
    payload = {
        "mimeType": "multipart/alternative",
        "headers": HEADERS,
        "parts": [{"mimeType": "text/plain", "body": {"attachmentId": "att-9", "size": len(long_text)}}],
    }
    requested = []

    def fetch(att_id):
        requested.append(att_id)
        return _b64(long_text)

    msg = parse_gmail_message(_raw(payload, snippet="line of a long email"), fetch_attachment=fetch)
    assert requested == ["att-9"]
    assert msg.body == long_text.strip()


def test_parse_does_not_fetch_real_attachments():
    payload = {
        "mimeType": "multipart/mixed",
        "headers": HEADERS,
        "parts": [
            {"mimeType": "text/plain", "body": {"data": _b64("short")}},
            {"mimeType": "application/pdf", "filename": "a.pdf", "body": {"attachmentId": "pdf-1"}},
        ],
    }

    def fetch(att_id):
        raise AssertionError("file attachments must not be downloaded")

    assert parse_gmail_message(_raw(payload), fetch_attachment=fetch).body == "short"


def test_provider_fetches_referenced_body_via_attachments_api():
    long_text = "x" * 200_000
    raw = _raw(
        {"mimeType": "text/plain", "headers": HEADERS, "body": {"attachmentId": "att-1", "size": 200_000}},
        msg_id="big",
        snippet="xxx",
    )
    stub = _StubMessages([{"messages": [{"id": "big"}]}], {"big": raw}, {("big", "att-1"): _b64(long_text)})

    msgs = GmailProvider(_StubService(stub)).fetch_new(datetime(2026, 11, 1, tzinfo=UTC))

    assert msgs[0].body == long_text
    assert stub.attachment_calls == [{"userId": "me", "messageId": "big", "id": "att-1"}]
