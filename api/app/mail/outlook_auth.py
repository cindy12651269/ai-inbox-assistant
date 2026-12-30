"""Sign-in for a personal Microsoft account (device code flow, a public client with no secret).

The token file holds the refresh token: it is a SECRET, written 0600 and replaced atomically each
time Microsoft rotates it. No token or device code is ever logged or put in an error: an error
names the HTTP status or Microsoft's short error code, never a response body.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
SEND_PERMISSION = "Mail.Send"
SCOPES = ("Mail.ReadWrite", SEND_PERMISSION, "User.Read", "offline_access")
TIMEOUT_S = 60
_EARLY_S = 60  # refresh a little before the access token runs out
_ERROR_CODE = re.compile(r"[a-z_]{1,64}")


class OutlookAuthError(RuntimeError):
    pass


def http_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_S)


def _post(client: httpx.Client, path: str, data: dict[str, str]) -> tuple[int, dict[str, Any]]:
    response = client.post(f"{AUTHORITY}/{path}", data=data)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body if isinstance(body, dict) else {}


def _error(status: int, body: dict[str, Any]) -> str:
    code = body.get("error")
    return code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else f"HTTP {status}"


def _write_token(path: Path, token: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".token-")  # created 0600
    try:
        with os.fdopen(handle, "w") as file:
            json.dump(token, file)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _stored(body: dict[str, Any], now: float, previous: dict[str, Any]) -> dict[str, Any]:
    refresh = body.get("refresh_token") or previous.get("refresh_token")
    if not body.get("access_token") or not refresh:
        raise OutlookAuthError("Microsoft gave no usable token")
    return {
        "access_token": body["access_token"],
        "refresh_token": refresh,
        "scope": body.get("scope") or previous.get("scope", ""),
        "expires_at": now + float(body.get("expires_in", 0)),
    }


class TokenSource:
    """The access token of the stored sign-in, refreshed when it is about to run out."""

    def __init__(
        self,
        client_id: str,
        path: Path,
        *,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_id = client_id
        self._path = path
        self._client = client or http_client()
        self._clock = clock

    def _read(self) -> dict[str, Any]:
        if not self._path.exists():
            raise OutlookAuthError(f"No Outlook token at {self._path}; run `python -m app.cli.outlook_auth`")
        try:
            token = json.loads(self._path.read_text())
        except ValueError:
            token = None
        if not isinstance(token, dict):
            raise OutlookAuthError("the Outlook token file is unreadable; run outlook_auth again")
        return token

    def granted(self, permission: str) -> bool:
        scopes = str(self._read().get("scope", "")).lower().split()
        return any(s.rsplit("/", 1)[-1] == permission.lower() for s in scopes)

    def access_token(self) -> str:
        token = self._read()  # another process may have rotated it
        if token.get("access_token") and token.get("expires_at", 0) - _EARLY_S > self._clock():
            return token["access_token"]
        status, body = _post(
            self._client,
            "token",
            {
                "client_id": self._client_id,
                "grant_type": "refresh_token",
                "refresh_token": token.get("refresh_token", ""),
                "scope": " ".join(SCOPES),
            },
        )
        if status != 200:
            raise OutlookAuthError(
                f"the Outlook sign-in could not be refreshed ({_error(status, body)}); run outlook_auth again"
            )
        token = _stored(body, self._clock(), token)
        _write_token(self._path, token)
        return token["access_token"]


def authorize_device(
    client_id: str,
    path: Path,
    *,
    say: Callable[[str], None],
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> None:
    """Show the address and the code to type there, wait for the sign-in and store the token."""
    client = client or http_client()
    status, started = _post(client, "devicecode", {"client_id": client_id, "scope": " ".join(SCOPES)})
    if status != 200 or not all(started.get(k) for k in ("device_code", "user_code", "verification_uri")):
        raise OutlookAuthError(f"the sign-in could not be started ({_error(status, started)})")
    # The short code the person types. The device code, which gets the tokens, is never shown.
    say(f"Open {started['verification_uri']} and enter the code {started['user_code']}")
    interval = float(started.get("interval", 5))
    deadline = clock() + float(started.get("expires_in", 900))
    while clock() < deadline:
        sleep(interval)
        status, body = _post(
            client,
            "token",
            {
                "client_id": client_id,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "device_code": started["device_code"],
            },
        )
        if status == 200:
            _write_token(path, _stored(body, clock(), {}))
            return
        code = _error(status, body)
        if code == "slow_down":  # RFC 8628
            interval += 5
        elif code != "authorization_pending":
            raise OutlookAuthError(f"sign-in failed ({code})")
    raise OutlookAuthError("the code expired before the sign-in was done")
