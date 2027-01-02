"""HubSpot as a CRMProvider (task 2.13, ADR 0046), over its REST API of version 2026-09.

Sign-in: a service key as a bearer token, with the scopes crm.objects.contacts.read and .write.
https://developers.hubspot.com/docs/apps/developer-platform/build-apps/authentication/account-service-keys

Notes and tasks are activities on HubSpot's own timeline: neither is a message to the contact. An
address is only ever in a request's body, never in a URL. httpx's transport is used without its
client, which logs every URL and would follow proxies, .netrc and cookies; so a redirect is an answer
like any other. Of an answer only the ids and the two name fields are read; nothing of it is kept in
an error or a log.
"""

from __future__ import annotations

import html
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.domain.crm import (
    CALL_TIMEOUT_S,
    CHANNELS,
    CrmContact,
    CrmError,
    CrmProblem,
    CrmTask,
    Interaction,
    checked_id,
)
from app.send.deadline import DeadlineExceeded, call_with_deadline

BASE_URL = "https://api.hubapi.com"
OBJECTS = "/crm/objects/2026-09"
# HubSpot's own ids for "note to contact" and "task to contact".
NOTE_TO_CONTACT, TASK_TO_CONTACT = 202, 204
PRIORITY = {"low": "LOW", "normal": "MEDIUM", "high": "HIGH", "urgent": "HIGH"}
MAX_ANSWER_BYTES = 1_000_000


class HubSpotProvider:
    def __init__(
        self,
        token: str,
        *,
        base_url: str = BASE_URL,
        timeout_s: float = CALL_TIMEOUT_S,
        transport: Callable[[], httpx.BaseTransport] = httpx.HTTPTransport,
    ) -> None:
        self._token = token
        self._base_url = base_url
        self._timeout_s = timeout_s
        self._transport = transport

    def __repr__(self) -> str:
        return "HubSpotProvider(<hidden>)"

    # --- contacts

    def upsert_contact(self, contact: CrmContact) -> str:
        found = self._find_contact(contact.email)
        if found is None:
            try:
                made = self._call(
                    "POST",
                    "/contacts",
                    {"properties": {"email": contact.email, **_name_fields(contact.name)}},
                )
                return checked_id(made.get("id"))
            except CrmError as exc:
                # Someone else created it in between, or an earlier call did and its answer was lost.
                if exc.http_status != 409 or (found := self._find_contact(contact.email)) is None:
                    raise
        contact_id, has_name = found
        if not has_name and (fields := _name_fields(contact.name)):
            self._call("PATCH", f"/contacts/{contact_id}", {"properties": fields})
        return contact_id

    def _find_contact(self, email: str) -> tuple[str, bool] | None:
        """(id, whether it has any name). Read by its unique key, not searched: a contact made a moment
        ago is found."""
        try:
            answer = self._call(
                "POST",
                "/contacts/batch/read",
                {"idProperty": "email", "inputs": [{"id": email}], "properties": ["firstname", "lastname"]},
            )
        except CrmError as exc:
            if exc.http_status == 404:
                return None
            raise
        results = _results(answer)
        if not results:
            return None
        properties = results[0].get("properties") or {}
        named = any((properties.get(name) or "").strip() for name in ("firstname", "lastname"))
        return checked_id(results[0].get("id")), named

    # --- the timeline

    def log_interaction(self, contact_id: str, interaction: Interaction, *, look_first: bool) -> str:
        lines = [
            "Reply approved in AI Inbox",
            f"Channel: {CHANNELS.get(interaction.channel, 'Other')}",
            f"Category: {interaction.category}",
            f"Urgency: {interaction.urgency}",
        ]
        text = [html.escape(line) for line in lines]
        if interaction.link:
            link = html.escape(interaction.link, quote=True)
            text.append(f'<a href="{link}">Open the reply</a>')
        text.append(f"Reference: {interaction.reference}")
        return self._activity(
            "/notes",
            {"hs_timestamp": _time(interaction.at), "hs_note_body": "<br>".join(text)},
            NOTE_TO_CONTACT,
            contact_id,
            ("hs_note_body", interaction.reference) if look_first else None,
        )

    def create_task(self, contact_id: str, task: CrmTask, *, look_first: bool) -> str:
        return self._activity(
            "/tasks",
            {
                "hs_timestamp": _time(task.at),
                "hs_task_subject": task.title,
                "hs_task_body": f"Urgency: {html.escape(task.urgency)}<br>Reference: {task.reference}",
                "hs_task_status": "NOT_STARTED",
                "hs_task_priority": PRIORITY.get(task.urgency, "MEDIUM"),
                "hs_task_type": "TODO",
            },
            TASK_TO_CONTACT,
            contact_id,
            ("hs_task_body", task.reference) if look_first else None,
        )

    def _activity(
        self,
        path: str,
        properties: dict[str, str],
        association: int,
        contact_id: str,
        look_for: tuple[str, str] | None,
    ) -> str:
        if look_for is not None and (earlier := self._search(path, *look_for)) is not None:
            return earlier
        link = {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": association}
        made = self._call(
            "POST",
            path,
            {"properties": properties, "associations": [{"to": {"id": contact_id}, "types": [link]}]},
        )
        return checked_id(made.get("id"))

    def _search(self, path: str, name: str, reference: str) -> str | None:
        """What an earlier attempt made. The search can lag behind by some moments."""
        found = _results(
            self._call(
                "POST",
                f"{path}/search",
                {
                    "filterGroups": [
                        {
                            "filters": [
                                {"propertyName": name, "operator": "CONTAINS_TOKEN", "value": reference}
                            ]
                        }
                    ],
                    "properties": [name],
                    "limit": 10,
                },
            )
        )
        for one in found:
            if reference in ((one.get("properties") or {}).get(name) or ""):
                return checked_id(one.get("id"))
        return None

    # --- one call

    def _call(self, method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """The answer of a 2xx. httpx limits each step; the deadline limits the whole call. Past it
        the call may still get through, which is why the next attempt looks first."""
        content = json.dumps(body).encode()
        try:
            status, headers, answer = call_with_deadline(
                lambda: self._request(method, path, content), self._timeout_s, f"crm:{uuid.uuid4()}"
            )
        except (DeadlineExceeded, httpx.TimeoutException):
            raise CrmError(problem=CrmProblem.TIMEOUT) from None
        except httpx.ConnectError:
            raise CrmError(problem=CrmProblem.CONNECT_FAILED) from None
        except httpx.HTTPError:
            raise CrmError(problem=CrmProblem.NETWORK_ERROR) from None
        except CrmError:
            raise
        except Exception:  # its words could hold anything
            raise CrmError(problem=CrmProblem.UNEXPECTED) from None
        if not 200 <= status <= 299:
            raise CrmError(http_status=status, retry_after=_retry_after(headers.get("retry-after")))
        try:
            parsed = json.loads(answer)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise CrmError(problem=CrmProblem.BAD_ANSWER)
        return parsed

    def _request(self, method: str, path: str, content: bytes) -> tuple[int, httpx.Headers, bytes]:
        request = httpx.Request(
            method,
            f"{self._base_url}{OBJECTS}{path}",
            content=content,
            headers={
                "authorization": f"Bearer {self._token}",
                "content-type": "application/json",
                "accept-encoding": "identity",
                "user-agent": "ai-inbox-crm/1",
            },
            extensions={"timeout": httpx.Timeout(self._timeout_s).as_dict()},
        )
        with self._transport() as transport:
            response = transport.handle_request(request)
            answer = b""
            try:
                if 200 <= response.status_code <= 299:  # an error's words are not even read
                    for part in response.iter_raw():
                        answer += part
                        if len(answer) > MAX_ANSWER_BYTES:
                            raise CrmError(problem=CrmProblem.BAD_ANSWER)
            finally:
                response.close()
            return response.status_code, response.headers, answer


def _name_fields(name: str | None) -> dict[str, str]:
    """HubSpot keeps two fields and we keep one name: the last word is taken for the last name."""
    words = (name or "").split()
    if len(words) < 2:
        return {"firstname": words[0]} if words else {}
    return {"firstname": " ".join(words[:-1]), "lastname": words[-1]}


def _results(answer: dict[str, Any]) -> list[dict[str, Any]]:
    results = answer.get("results")
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        raise CrmError(problem=CrmProblem.BAD_ANSWER)
    return results


def _time(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _retry_after(value: str | None) -> timedelta | None:
    """Seconds or a date, as HTTP has it. None for anything else."""
    if value is None:
        return None
    if value.isascii() and value.isdigit() and len(value) <= 9:
        return timedelta(seconds=int(value))
    try:
        until = parsedate_to_datetime(value)
    except ValueError:
        return None
    if until.tzinfo is None:
        return None
    return max(until - datetime.now(UTC), timedelta())
