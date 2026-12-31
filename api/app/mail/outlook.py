"""An Outlook.com mailbox through Microsoft Graph v1.0 (task 2.7, ADR 0032).

Errors name a status, never a response body. A reply is built as a draft first, so that its id is
known before it is sent; the draft carries our Message-ID in an extended property, because the docs
do not say that Graph keeps a Message-ID a client sets.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.domain.mail import (
    InboundAttachment,
    InboundMessage,
    OutboundMessage,
    SendRejected,
    SentCandidate,
    limit_body,
)
from app.domain.mailbox import mailbox_id
from app.domain.sending import http_status_is_definite_refusal
from app.mail.text import html_to_text

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
# Where our Message-ID is kept on a message we send. The GUID only has to stay the same.
MESSAGE_ID_PROPERTY = "String {6f1c0b7e-3a52-4d8e-9b1a-2c7d5e8f4a31} Name ai-inbox-message-id"
MAX_RETRIES = 3
MAX_RETRY_AFTER_S = 60
MAX_MESSAGE_ID = 512
_FILE = "#microsoft.graph.fileAttachment"
_LIST_FIELDS = "id,conversationId,from,subject,body,receivedDateTime,internetMessageId,hasAttachments"
_SENT_FIELDS = "id,conversationId,subject,body,sentDateTime,toRecipients,ccRecipients,bccRecipients"


class GraphError(Exception):
    def __init__(self, status: int | None, what: str) -> None:
        super().__init__(f"graph {what}: HTTP {status}")
        self.status = status


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _graph_time(at: datetime) -> str:
    at = at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _path(message_id: str) -> str:
    return f"/me/messages/{quote(message_id, safe='')}"


def _body_text(body: dict[str, Any] | None) -> str:
    content = (body or {}).get("content") or ""
    if (body or {}).get("contentType", "").lower() == "html":
        return html_to_text(content)
    return content.strip()


def _address(recipient: dict[str, Any] | None) -> str:
    return ((recipient or {}).get("emailAddress") or {}).get("address") or ""


class OutlookProvider:
    """MailProvider over Graph. `tokens` gives an access token; `client` is replaced in tests."""

    name = "outlook"
    miss_proves_not_sent = True  # sending a draft keeps the message in Sent Items

    def __init__(
        self,
        tokens: Any,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._tokens = tokens
        self._client = client or httpx.Client(timeout=60)
        self._sleep = sleep
        self._mailbox: str | None = None

    @property
    def mailbox(self) -> str:
        """From the id of the signed-in account (`GET /me`), asked once."""
        if self._mailbox is None:
            me = self._get(f"{GRAPH}/me", params={"$select": "id"}).json()
            self._mailbox = mailbox_id(self.name, me.get("id") or "")
        return self._mailbox

    # --- HTTP ----------------------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._tokens.access_token()}",
            # Ids that stay the same when a message moves, and bodies as text.
            "Prefer": 'IdType="ImmutableId", outlook.body-content-type="text"',
        }

    def _get(self, url: str, **kwargs: Any) -> httpx.Response:
        """A read, tried again when Graph says to slow down. Only reads are ever repeated."""
        for attempt in range(MAX_RETRIES + 1):
            response = self._client.get(url, headers=self._headers(), **kwargs)
            if response.status_code != 429 or attempt == MAX_RETRIES:
                break
            wait = response.headers.get("retry-after", "")
            seconds = int(wait) if wait.isdigit() else 2**attempt
            if seconds > MAX_RETRY_AFTER_S:
                break
            self._sleep(seconds)
        if response.status_code != 200:
            raise GraphError(response.status_code, "read")
        return response

    def _call(self, method: str, path: str, headers: dict[str, str], **kwargs: Any) -> httpx.Response:
        response = self._client.request(method, f"{GRAPH}{path}", headers=headers, **kwargs)
        if not 200 <= response.status_code < 300:
            raise GraphError(response.status_code, method)
        return response

    def _pages(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        response = self._get(f"{GRAPH}{path}", params=params).json()
        items = list(response.get("value", []))
        while link := response.get("@odata.nextLink"):
            if not link.startswith("https://graph.microsoft.com/"):
                raise GraphError(None, "page link to another host")  # it would get our token
            response = self._get(link).json()  # the link already holds the query
            items += response.get("value", [])
        return items

    # --- reading -------------------------------------------------------------------------------

    def _attachments(self, message_id: str) -> tuple[InboundAttachment, ...]:
        found = []
        listed = self._pages(
            f"{_path(message_id)}/attachments", {"$select": "id,name,contentType,size,isInline"}
        )
        for item in listed:
            if item.get("@odata.type") != _FILE:
                continue  # an attached item or a link to a cloud file
            url = f"{GRAPH}{_path(message_id)}/attachments/{quote(item['id'], safe='')}/$value"
            found.append(
                InboundAttachment(
                    filename=item.get("name") or "attachment",
                    content_type=item.get("contentType") or "",
                    load=lambda url=url: self._get(url).content,
                    size=item.get("size"),
                    inline=bool(item.get("isInline")),
                )
            )
        return tuple(found)

    def fetch_new(self, since: datetime) -> list[InboundMessage]:
        items = self._pages(
            "/me/mailFolders/inbox/messages",
            {
                "$filter": f"receivedDateTime ge {_graph_time(since)}",
                "$orderby": "receivedDateTime",
                "$top": "50",
                "$select": _LIST_FIELDS,
            },
        )
        out = []
        for item in items:
            header = item.get("internetMessageId") or ""
            out.append(
                InboundMessage(
                    provider_id=item["id"],
                    thread_id=item.get("conversationId") or item["id"],
                    sender=_address(item.get("from")),
                    subject=item.get("subject") or "",
                    body=limit_body(_body_text(item.get("body"))),
                    received_at=_at(item["receivedDateTime"]),
                    attachments=self._attachments(item["id"]) if item.get("hasAttachments") else (),
                    rfc_message_id=header if 0 < len(header) <= MAX_MESSAGE_ID else None,
                )
            )
        return out

    def find_sent(self, message_id: str) -> str | None:
        found = self._with_message_id("/me/mailFolders/sentitems/messages", message_id)
        return found[0]["id"] if found else None

    def _with_message_id(self, path: str, message_id: str) -> list[dict[str, Any]]:
        matches = (
            f"singleValueExtendedProperties/Any(ep: ep/id eq {_literal(MESSAGE_ID_PROPERTY)} "
            f"and ep/value eq {_literal(message_id)})"
        )
        return self._pages(path, {"$filter": matches, "$select": "id"})

    # --- reads for the live check (app.cli.outlook_check) ----------------------------------------

    def find_anywhere(self, message_id: str) -> list[str]:
        """The ids of every message in the mailbox that carries our Message-ID."""
        return [item["id"] for item in self._with_message_id("/me/messages", message_id)]

    def read_message(self, provider_id: str) -> dict[str, Any] | None:
        """One message's folder, conversation and recipients; None when the id finds nothing."""
        fields = "id,parentFolderId,conversationId,toRecipients,ccRecipients,bccRecipients"
        try:
            return self._get(f"{GRAPH}{_path(provider_id)}", params={"$select": fields}).json()
        except GraphError as exc:
            if exc.status == 404:
                return None
            raise

    def sent_folder_id(self) -> str:
        return self._get(f"{GRAPH}/me/mailFolders/sentitems", params={"$select": "id"}).json()["id"]

    def list_sent_in_thread(self, thread_id: str, after: datetime) -> list[SentCandidate]:
        # Filtered by time only: the docs do not promise a filter on conversationId.
        items = self._pages(
            "/me/mailFolders/sentitems/messages",
            {
                "$filter": f"sentDateTime ge {_graph_time(after)}",
                "$orderby": "sentDateTime",
                "$top": "50",
                "$select": _SENT_FIELDS,
            },
        )
        out = []
        for item in items:
            if item.get("conversationId") != thread_id:
                continue
            recipients = frozenset(
                _address(r).lower()
                for field in ("toRecipients", "ccRecipients", "bccRecipients")
                for r in item.get(field) or []
                if _address(r)
            )
            out.append(
                SentCandidate(
                    item["id"],
                    item.get("subject") or "",
                    recipients,
                    _body_text(item.get("body")),
                    _at(item["sentDateTime"]),
                )
            )
        return out

    # --- sending -------------------------------------------------------------------------------

    def send(self, message: OutboundMessage) -> str:
        """Only the send layer may call this. Draft, then send: a failure before /send means that
        nothing left, a 4xx of /send (but 408) too, and the unsent draft is deleted; anything else
        of /send is unclear, and the draft is left alone."""
        draft_id: str | None = None
        headers: dict[str, str] = {}
        try:
            if not message.in_reply_to_provider_id:
                raise ValueError("no message to reply to")
            headers = self._headers()  # a token problem is found before /send, not during it
            created = self._call(
                "POST", f"{_path(message.in_reply_to_provider_id)}/createReply", headers
            ).json()
            draft_id = created["id"]
            self._call("PATCH", _path(draft_id), headers, json=self._draft(message))
        except Exception as exc:
            if draft_id is not None:
                self._discard(draft_id, headers)
            status = getattr(exc, "status", None)
            raise SendRejected(f"outlook: nothing was sent ({status or type(exc).__name__})") from exc
        try:
            self._call("POST", f"{_path(draft_id)}/send", headers)
        except GraphError as exc:
            if http_status_is_definite_refusal(exc.status):
                self._discard(draft_id, headers)
                raise SendRejected(f"outlook refused the message: HTTP {exc.status}") from exc
            raise
        return draft_id

    def _draft(self, message: OutboundMessage) -> dict[str, Any]:
        # createReply may take the recipients from Reply-To: only the stored sender gets it.
        return {
            "toRecipients": [{"emailAddress": {"address": message.to}}],
            "ccRecipients": [],
            "bccRecipients": [],
            "subject": message.subject,
            "body": {"contentType": "text", "content": message.body},
            "singleValueExtendedProperties": [{"id": MESSAGE_ID_PROPERTY, "value": message.message_id or ""}],
        }

    def _discard(self, draft_id: str, headers: dict[str, str]) -> None:
        """One try to delete the unsent draft, so that nobody sends it by hand later."""
        with suppress(Exception):
            self._call("DELETE", _path(draft_id), headers)
            return
        log.warning("outlook: an unsent draft was left in Drafts")
