"""Gmail provider (OAuth Desktop flow, test mode).

Google client libraries are imported lazily inside the functions that need them, so importing this
module (and running the test suite) never loads them or touches the network.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import Any

from app.config import Settings
from app.domain.mail import (
    InboundAttachment,
    InboundMessage,
    OutboundMessage,
    SendRejected,
    SentCandidate,
)
from app.domain.mailbox import mailbox_id
from app.domain.sending import http_status_is_definite_refusal

READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
SCOPES = (READONLY_SCOPE, SEND_SCOPE)
# Every Gmail HTTP call times out after this; the send lease (config.MIN_SEND_LEASE_S) outlasts it.
GMAIL_HTTP_TIMEOUT_S = 60
# A Message-ID header longer than this is not stored (RFC 5322 caps a line at 998 characters).
MAX_MESSAGE_ID = 512

_TAG = re.compile(r"<[^>]+>")
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1>", re.IGNORECASE | re.DOTALL)


def _client_config(settings: Settings) -> dict[str, Any]:
    if not settings.google_client_id or not settings.google_client_secret:
        raise RuntimeError("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set in the environment")
    return {
        "installed": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def authorize_interactive(settings: Settings) -> None:
    """Run the Desktop OAuth consent in a browser and store the token at GMAIL_TOKEN_PATH (0600)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(_client_config(settings), scopes=list(SCOPES))
    # prompt=consent: Google re-issues the refresh token with every scope, including gmail.send
    # for a token first granted read-only.
    creds = flow.run_local_server(port=0, prompt="consent")
    _write_token(settings, creds.to_json())


def _write_token(settings: Settings, token_json: str) -> None:
    path = settings.gmail_token_path
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text(token_json)


# --- pure parsing helpers (tested without Google libraries) ---------------------------------


def _b64bytes(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _b64decode(data: str) -> str:
    return _b64bytes(data).decode("utf-8", errors="replace")


def _attachment(part: dict[str, Any], fetch: Callable[[str], str] | None) -> InboundAttachment:
    """Describe a file part. Nothing is downloaded until `load` is called."""
    body = part.get("body") or {}

    def load() -> bytes:
        data = body.get("data")
        if not data and body.get("attachmentId") and fetch is not None:
            data = fetch(body["attachmentId"])
        try:
            return _b64bytes(data or "")
        except binascii.Error:
            return b""  # unreadable for good: rejected as empty instead of failing every fetch

    headers = {h["name"].lower(): h["value"] for h in part.get("headers", []) or []}
    return InboundAttachment(
        filename=part["filename"],
        content_type=part.get("mimeType", ""),
        load=load,
        size=body.get("size"),
        inline=headers.get("content-disposition", "").strip().lower().startswith("inline"),
    )


def _walk_parts(part: dict[str, Any]):
    yield part
    for child in part.get("parts", []) or []:
        yield from _walk_parts(child)


def _html_to_text(raw_html: str) -> str:
    text = _SCRIPT_STYLE.sub("", raw_html)
    text = re.sub(r"<br\s*/?>|</p>", "\n", text, flags=re.IGNORECASE)
    text = html.unescape(_TAG.sub("", text))
    return re.sub(r"[ \t]+", " ", text).strip()


def parse_gmail_message(
    raw: dict[str, Any], fetch_attachment: Callable[[str], str] | None = None
) -> InboundMessage:
    """Turn a `users.messages.get(format="full")` response into an InboundMessage.

    Gmail returns large text parts as `body.attachmentId` without inline `data`. For those,
    `fetch_attachment(attachment_id)` must return the part's base64url data; without it the part
    cannot be read and the body falls back to the next part (or the snippet). File attachments are
    only described here; their bytes are fetched when the caller asks (`InboundAttachment.load`).
    """
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}

    plain: str | None = None
    html_body: str | None = None
    attachments: list[InboundAttachment] = []
    for part in _walk_parts(payload):
        mime = part.get("mimeType", "")
        filename = part.get("filename") or ""
        part_body = part.get("body") or {}
        if filename:
            attachments.append(_attachment(part, fetch_attachment))
            continue
        wanted = (mime == "text/plain" and plain is None) or (mime == "text/html" and html_body is None)
        if not wanted:
            continue
        data = part_body.get("data")
        if not data and part_body.get("attachmentId") and fetch_attachment is not None:
            data = fetch_attachment(part_body["attachmentId"])
        if not data:
            continue
        if mime == "text/plain":
            plain = _b64decode(data)
        else:
            html_body = _b64decode(data)

    if plain is not None:
        body = plain.strip()
    elif html_body is not None:
        body = _html_to_text(html_body)
    else:
        body = raw.get("snippet", "")

    message_id_header = headers.get("message-id", "").strip()
    received_at = datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=UTC)
    _name, sender_addr = parseaddr(headers.get("from", ""))
    return InboundMessage(
        provider_id=raw["id"],
        thread_id=raw.get("threadId", raw["id"]),
        sender=sender_addr or headers.get("from", ""),
        subject=headers.get("subject", ""),
        body=body,
        received_at=received_at,
        attachments=tuple(attachments),
        rfc_message_id=message_id_header
        if message_id_header and len(message_id_header) <= MAX_MESSAGE_ID and "\x00" not in message_id_header
        else None,
    )


def build_raw_message(message: OutboundMessage, *, sender: str = "me") -> str:
    """Build the base64url-encoded RFC 2822 message Gmail's send API expects."""
    mime = EmailMessage()
    mime["To"] = message.to
    if sender != "me":
        mime["From"] = sender
    mime["Subject"] = message.subject
    if message.message_id:
        mime["Message-ID"] = message.message_id
    if message.in_reply_to:
        mime["In-Reply-To"] = message.in_reply_to
    references = message.references or message.in_reply_to
    if references:
        mime["References"] = references
    mime.set_content(message.body)
    return base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")


# --- provider -------------------------------------------------------------------------------


class GmailProvider:
    """MailProvider backed by the Gmail API.

    Pass `service` to inject a stub (tests); otherwise use `from_token`.
    """

    name = "gmail"

    def __init__(self, service: Any, *, user_id: str = "me") -> None:
        self._service = service
        self._user_id = user_id
        self._mailbox: str | None = None

    @property
    def mailbox(self) -> str:
        """From the address of the signed-in account (`users.getProfile`), asked once."""
        if self._mailbox is None:
            profile = self._service.users().getProfile(userId=self._user_id).execute()
            self._mailbox = mailbox_id(self.name, profile.get("emailAddress", ""))
        return self._mailbox

    @classmethod
    def from_token(cls, settings: Settings, *, require_send: bool = False) -> GmailProvider:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        path = settings.gmail_token_path
        if not path.exists():
            raise RuntimeError(f"No Gmail token at {path}; run `python -m app.cli.gmail_auth` first")
        creds = Credentials.from_authorized_user_file(str(path))
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                _write_token(settings, creds.to_json())
            else:
                raise RuntimeError("Gmail token is invalid; run `python -m app.cli.gmail_auth` again")
        if require_send and not has_send_scope(creds):
            raise RuntimeError(
                "The Gmail token was not granted gmail.send; run `python -m app.cli.gmail_auth` again"
            )
        import google_auth_httplib2
        import httplib2

        http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=GMAIL_HTTP_TIMEOUT_S))
        service = build("gmail", "v1", http=http, cache_discovery=False)
        return cls(service)

    def _list_ids(self, query: str) -> list[str]:
        ids: list[str] = []
        page_token: str | None = None
        messages = self._service.users().messages()
        while True:
            resp = messages.list(userId=self._user_id, q=query, pageToken=page_token).execute()
            ids.extend(m["id"] for m in resp.get("messages", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                return ids

    def fetch_exactly_one(self, query: str) -> InboundMessage:
        """The one message matching a Gmail search; ValueError if it matches none or several.

        Only message ids are listed first: nothing is downloaded unless exactly one matches.
        """
        ids = self._list_ids(query)
        if len(ids) != 1:
            raise ValueError(f"the Gmail query matched {len(ids)} messages; expected exactly 1")
        messages = self._service.users().messages()
        raw = messages.get(userId=self._user_id, id=ids[0], format="full").execute()
        return parse_gmail_message(raw, fetch_attachment=self._attachment_fetcher(ids[0]))

    def fetch_new(self, since: datetime) -> list[InboundMessage]:
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        query = f"after:{int(since.timestamp())} -in:sent -in:drafts"
        messages = self._service.users().messages()
        out: list[InboundMessage] = []
        for msg_id in self._list_ids(query):
            raw = messages.get(userId=self._user_id, id=msg_id, format="full").execute()
            out.append(parse_gmail_message(raw, fetch_attachment=self._attachment_fetcher(msg_id)))
        return out

    def _attachment_fetcher(self, msg_id: str) -> Callable[[str], str]:
        def fetch(attachment_id: str) -> str:
            attachments = self._service.users().messages().attachments()
            resp = attachments.get(userId=self._user_id, messageId=msg_id, id=attachment_id).execute()
            return resp.get("data", "")

        return fetch

    def send(self, message: OutboundMessage) -> str:
        """Send in the message's thread and return Gmail's message id.

        Only the send layer (`app/send/`) may call this; it checks approval and consent first
        (enforced by tests/test_architecture.py). Raises SendRejected only when Gmail definitely
        refused the message (HTTP 4xx other than 408); timeouts, 5xx and connection errors
        propagate as they are, because the message may have left.
        """
        body: dict[str, Any] = {"raw": build_raw_message(message)}
        if message.thread_id:
            body["threadId"] = message.thread_id
        try:
            resp = self._service.users().messages().send(userId=self._user_id, body=body).execute()
        except Exception as exc:
            status = _http_status(exc)
            if http_status_is_definite_refusal(status):
                raise SendRejected(f"gmail refused the message: HTTP {status}") from exc
            raise
        return resp["id"]

    def find_sent(self, message_id: str) -> str | None:
        """Gmail's id of a sent message with this Message-ID header (`rfc822msgid:` search).

        Gmail may rewrite a custom Message-ID on send; this must be verified on a real send
        (ADR 0007). If it is rewritten, this search misses; the send layer then falls back to
        `list_sent_in_thread` and a strict match on the draft (ADR 0023).
        """
        query = f"rfc822msgid:{message_id.strip('<>')} in:sent"
        ids = self._list_ids(query)
        return ids[0] if ids else None

    def list_sent_in_thread(self, thread_id: str, after: datetime) -> list[SentCandidate]:
        """Our sent messages in a thread at or after `after` (the fallback when Gmail rewrote our
        Message-ID, ADR 0023). Read-only. The caller decides which one, if any, is the draft's."""
        thread = (
            self._service.users().threads().get(userId=self._user_id, id=thread_id, format="full").execute()
        )
        out: list[SentCandidate] = []
        for raw in thread.get("messages", []):
            if "SENT" not in raw.get("labelIds", []):
                continue
            sent_at = datetime.fromtimestamp(int(raw["internalDate"]) / 1000, tz=UTC)
            if sent_at < after:
                continue
            headers = {h["name"].lower(): h["value"] for h in raw.get("payload", {}).get("headers", [])}
            header_values = [headers[k] for k in ("to", "cc", "bcc") if headers.get(k)]
            recipients = frozenset(addr.lower() for _name, addr in getaddresses(header_values) if addr)
            parsed = parse_gmail_message(raw, fetch_attachment=self._attachment_fetcher(raw["id"]))
            out.append(SentCandidate(raw["id"], parsed.subject, recipients, parsed.body, sent_at))
        return out


def _http_status(exc: Exception) -> int | None:
    """The HTTP status of a googleapiclient HttpError, read without importing the library."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def has_send_scope(creds: Any) -> bool:
    """Whether the credentials were granted gmail.send. Uses the scopes Google reported on the last
    token refresh when known, else the scopes stored with the token."""
    granted = getattr(creds, "granted_scopes", None) or getattr(creds, "scopes", None) or ()
    return SEND_SCOPE in set(granted)


def granted_scope_names(settings: Settings) -> list[str]:
    """Refresh the stored token and return the scope names Google granted. Never returns or prints
    the token itself."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = settings.gmail_token_path
    if not path.exists():
        raise RuntimeError(f"No Gmail token at {path}; run `python -m app.cli.gmail_auth` first")
    creds = Credentials.from_authorized_user_file(str(path))
    if creds.refresh_token:
        creds.refresh(Request())  # the refresh response says which scopes were really granted
        _write_token(settings, creds.to_json())
    return sorted(set(getattr(creds, "granted_scopes", None) or creds.scopes or ()))
