"""An in-memory Microsoft Graph, with just the requests `OutlookProvider` makes."""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import unquote

import httpx

from app.mail.outlook import MESSAGE_ID_PROPERTY, OutlookProvider

ACCOUNT_ID = "00000000000000ab"
TOKEN = "access-token-secret"


class Tokens:
    def access_token(self) -> str:
        return TOKEN


class Graph:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.folders: dict[str, dict[str, dict]] = {"inbox": {}, "sentitems": {}, "drafts": {}}
        self.files: dict[str, list[tuple[dict, bytes]]] = {}
        self.requests: list[httpx.Request] = []
        # step -> a status or an exception, for: me, list, createReply, patch, send, delete
        self.fail: dict[str, object] = {}
        self.throttle = 0  # reads answered 429 before they work
        self.retry_after = "2"
        self.page_size = 50
        self.slept: list[float] = []

    def provider(self) -> OutlookProvider:
        client = httpx.Client(transport=httpx.MockTransport(self.handle))
        return OutlookProvider(Tokens(), client=client, sleep=self.slept.append)

    def deliver(self, message_id, at, *, sender, subject, body, conversation, attachment=None) -> None:
        self.folders["inbox"][message_id] = {
            "id": message_id,
            "conversationId": conversation,
            "from": {"emailAddress": {"address": sender}},
            "subject": subject,
            "body": {"contentType": "text", "content": body},
            "receivedDateTime": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "internetMessageId": f"<{message_id}@example.com>",
            "hasAttachments": bool(attachment),
        }
        if attachment:
            name, content = attachment
            meta = {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "id": "att-1",
                "name": name,
                "contentType": "application/pdf",
                "size": len(content),
                "isInline": False,
            }
            self.files[message_id] = [(meta, content)]

    def _step(self, step: str) -> httpx.Response | None:
        failure = self.fail.get(step)
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, int):
            return httpx.Response(failure, json={"error": {"message": "body with someone@example.com"}})
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "graph.microsoft.com"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert 'IdType="ImmutableId"' in request.headers["prefer"]
        # Split while still encoded: an id may hold "/". `%24value` is `$value`.
        raw = request.url.raw_path.decode().split("?")[0]
        path = raw.removeprefix("/v1.0").replace("%24value", "$value")
        if request.method == "GET":
            return self._read(request, path)
        if match := re.fullmatch(r"/me/messages/([^/]+)/createReply", path):
            return self._step("createReply") or self._create_reply(unquote(match.group(1)))
        if match := re.fullmatch(r"/me/messages/([^/]+)/send", path):
            return self._step("send") or self._send(unquote(match.group(1)))
        message_id = unquote(path.removeprefix("/me/messages/"))
        if request.method == "PATCH":
            if failed := self._step("patch"):
                return failed
            self.folders["drafts"][message_id].update(json.loads(request.content))
            return httpx.Response(200, json={"id": message_id})
        assert request.method == "DELETE"
        if failed := self._step("delete"):
            return failed
        del self.folders["drafts"][message_id]
        return httpx.Response(204)

    def _read(self, request: httpx.Request, path: str) -> httpx.Response:
        if self.throttle:
            self.throttle -= 1
            return httpx.Response(429, headers={"Retry-After": self.retry_after})
        if path == "/me":
            return self._step("me") or httpx.Response(200, json={"id": ACCOUNT_ID})
        if failed := self._step("list"):
            return failed
        if match := re.fullmatch(r"/me/messages/([^/]+)/attachments", path):
            selected = {"@odata.type", *request.url.params["$select"].split(",")}
            listed = [m for m, _ in self.files[unquote(match.group(1))]]
            value = [{k: v for k, v in m.items() if k in selected} for m in listed]
            return httpx.Response(200, json={"value": value})
        if match := re.fullmatch(r"/me/messages/([^/]+)/attachments/([^/]+)/\$value", path):
            files = self.files[unquote(match.group(1))]
            content = next(c for m, c in files if m["id"] == unquote(match.group(2)))
            return httpx.Response(200, content=content)
        if match := re.fullmatch(r"/me/mailFolders/(\w+)", path):
            return httpx.Response(200, json={"id": f"folder-{match.group(1)}"})
        if match := re.fullmatch(r"/me/messages/([^/]+)", path):
            wanted_id = unquote(match.group(1))
            for name, messages in self.folders.items():
                if wanted_id in messages:
                    found = messages[wanted_id] | {"parentFolderId": f"folder-{name}"}
                    return httpx.Response(200, json=found)
            return httpx.Response(404)
        if path == "/me/messages":
            items = [m for messages in self.folders.values() for m in messages.values()]
        else:
            folder = re.fullmatch(r"/me/mailFolders/(inbox|sentitems)/messages", path).group(1)
            items = list(self.folders[folder].values())
        query = request.url.params
        wanted = query.get("$filter", "")
        if match := re.fullmatch(r"(receivedDateTime|sentDateTime) ge (\S+)", wanted):
            items = [m for m in items if m[match.group(1)] >= match.group(2)]
        elif "singleValueExtendedProperties" in wanted:
            value = re.search(r"ep/value eq '(.*)'\)$", wanted).group(1).replace("''", "'")
            items = [
                m
                for m in items
                if {"id": MESSAGE_ID_PROPERTY, "value": value} in m.get("singleValueExtendedProperties", [])
            ]
        start = int(query.get("skip", 0))
        answer: dict = {"value": items[start : start + self.page_size]}
        if start + self.page_size < len(items):
            answer["@odata.nextLink"] = str(request.url.copy_set_param("skip", start + self.page_size))
        return httpx.Response(200, json=answer)

    def _create_reply(self, original_id: str) -> httpx.Response:
        original = self.folders["inbox"].get(original_id)
        if original is None:
            return httpx.Response(404)
        draft_id = f"reply-{len(self.requests)}"
        self.folders["drafts"][draft_id] = {
            "id": draft_id,
            "conversationId": original["conversationId"],
            # As Graph may: taken from the original's Reply-To, not from its sender.
            "toRecipients": [{"emailAddress": {"address": "reply-to@elsewhere.example"}}],
            "ccRecipients": [{"emailAddress": {"address": "copied@elsewhere.example"}}],
        }
        return httpx.Response(201, json={"id": draft_id})

    def _send(self, draft_id: str) -> httpx.Response:
        draft = self.folders["drafts"].pop(draft_id)
        draft["sentDateTime"] = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.folders["sentitems"][draft_id] = draft  # the same immutable id
        return httpx.Response(202)
