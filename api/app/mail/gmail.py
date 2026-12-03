"""Gmail provider (OAuth Desktop flow, test mode).

Google client libraries are imported lazily inside the functions that need them, so importing this
module (and running the test suite) never loads them or touches the network.
"""

from __future__ import annotations

import base64
import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

from app.config import Settings
from app.domain.mail import InboundMessage, OutboundMessage

SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
)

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
    creds = flow.run_local_server(port=0)
    _write_token(settings, creds.to_json())


def _write_token(settings: Settings, token_json: str) -> None:
    path = settings.gmail_token_path
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text(token_json)


# --- pure parsing helpers (tested without Google libraries) ---------------------------------


def _b64decode(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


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
    cannot be read and the body falls back to the next part (or the snippet).
    """
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}

    plain: str | None = None
    html_body: str | None = None
    attachments: list[str] = []
    for part in _walk_parts(payload):
        mime = part.get("mimeType", "")
        filename = part.get("filename") or ""
        part_body = part.get("body") or {}
        if filename:
            attachments.append(filename)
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
    )


def build_raw_message(message: OutboundMessage, *, sender: str = "me") -> str:
    """Build the base64url-encoded RFC 2822 message Gmail's send API expects."""
    mime = EmailMessage()
    mime["To"] = message.to
    if sender != "me":
        mime["From"] = sender
    mime["Subject"] = message.subject
    if message.in_reply_to:
        mime["In-Reply-To"] = message.in_reply_to
        mime["References"] = message.in_reply_to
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

    @classmethod
    def from_token(cls, settings: Settings) -> GmailProvider:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        path = settings.gmail_token_path
        if not path.exists():
            raise RuntimeError(f"No Gmail token at {path}; run `python -m app.cli.gmail_auth` first")
        creds = Credentials.from_authorized_user_file(str(path), scopes=list(SCOPES))
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                _write_token(settings, creds.to_json())
            else:
                raise RuntimeError("Gmail token is invalid; run `python -m app.cli.gmail_auth` again")
        service = build("gmail", "v1", credentials=creds, cache_discovery=False)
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

    def send(self, message: OutboundMessage, *, thread_id: str | None = None) -> str:
        """Send and return Gmail's message id.

        Only the send layer (task 1.5) may call this: it checks consent and draft approval first.
        No endpoint calls it directly (enforced by tests/test_architecture.py).
        """
        body: dict[str, Any] = {"raw": build_raw_message(message)}
        if thread_id:
            body["threadId"] = thread_id
        resp = self._service.users().messages().send(userId=self._user_id, body=body).execute()
        return resp["id"]
