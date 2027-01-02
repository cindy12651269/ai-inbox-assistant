"""The QuickBooks connection (OAuth2, ADR 0048): the token file, its refresh, and the one-time sign-in.

The file holds the refresh token: it is a SECRET, written 0600 and replaced atomically. Intuit gives
a new refresh token from time to time, the old one then ends, and a second refresh with the old one
may end the connection. So a refresh is done under a lock that all processes of this computer share,
and it reads the file again once it has the lock. No token, code or answer is logged or put in an
error.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from app.accounting.http import OVER_HTTP, TIMEOUT_S, Answer, Transport, exchange, limited
from app.config import QuickBooksSettings
from app.domain.accounting import AccountingProblem, SyncError, Then

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPE = "com.intuit.quickbooks.accounting"  # the smallest one that can create an invoice
# Intuit takes `localhost` for a sandbox, but no IP address, and compares the whole address.
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"

EARLY_S = 120.0  # refresh a little before the access token runs out
LOCK_WAIT_S = 15.0  # longer than a refresh that another process has begun
_LOCK_LOOK_S = 0.05


def authorize_url(client_id: str, state: str) -> str:
    query = {
        "client_id": client_id,
        "scope": SCOPE,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "state": state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


@dataclass(frozen=True)
class Connection:
    company_id: str = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float
    refresh_expires_at: float

    @classmethod
    def load(cls, path: Path) -> Connection | None:
        try:
            stored = json.loads(path.read_text())
            return cls(
                company_id=str(stored["company_id"]),
                access_token=str(stored["access_token"]),
                refresh_token=str(stored["refresh_token"]),
                expires_at=float(stored["expires_at"]),
                refresh_expires_at=float(stored["refresh_expires_at"]),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, path: Path) -> None:
        """On the disk before the old file is gone: the new refresh token exists nowhere else."""
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".token-")  # created 0600
        try:
            with os.fdopen(handle, "w") as file:
                json.dump(self.__dict__, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)


class _Lock:
    """Held by one thread of one process. The system lets go of it if that process dies."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._file = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)

    def take(self, wait_s: float) -> bool:
        until = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                if time.monotonic() >= until:
                    os.close(self._file)
                    return False
                time.sleep(_LOCK_LOOK_S)

    def release(self) -> None:
        os.close(self._file)


class TokenSource:
    def __init__(
        self,
        settings: QuickBooksSettings,
        *,
        url: str = TOKEN_URL,
        timeout_s: float = TIMEOUT_S,
        lock_wait_s: float = LOCK_WAIT_S,
        transport: Transport = OVER_HTTP,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._path = settings.token_path
        self._url = url
        self._timeout_s = timeout_s
        self._lock_wait_s = lock_wait_s
        self._transport = transport
        self._clock = clock

    def __repr__(self) -> str:
        return "TokenSource(<hidden>)"

    def access_token(self, refused: str | None = None) -> str:
        """A token that should work. `refused`: one that the API has just turned down."""
        if (token := self._usable(self._stored(), refused)) is not None:
            return token
        lock = _Lock(self._path)
        if not lock.take(self._lock_wait_s):
            raise AccountingProblem(SyncError.TIMEOUT)

        def refresh() -> str:
            # All in one thread: if the time runs out, a late answer is still stored, and no other
            # process can start a refresh before it is.
            try:
                stored = self._stored()  # another process may have been first
                if (token := self._usable(stored, refused)) is not None:
                    return token
                form = {"grant_type": "refresh_token", "refresh_token": stored.refresh_token}
                new = self._ask(form, stored.company_id)
                new.save(self._path)
                return new.access_token
            finally:
                lock.release()

        return limited(refresh, self._timeout_s, "refresh")

    def connect(self, code: str, company_id: str) -> None:
        """Trade the code of a sign-in for tokens, and store them."""
        lock = _Lock(self._path)
        if not lock.take(self._lock_wait_s):
            raise AccountingProblem(SyncError.TIMEOUT)

        def trade() -> None:
            try:
                form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}
                self._ask(form, company_id).save(self._path)
            finally:
                lock.release()

        limited(trade, self._timeout_s, "connect")

    def _stored(self) -> Connection:
        stored = Connection.load(self._path)
        if stored is None or stored.company_id != self._settings.company_id:
            raise AccountingProblem(SyncError.NOT_CONNECTED, Then.PAUSE)
        return stored

    def _usable(self, stored: Connection, refused: str | None) -> str | None:
        fresh = stored.expires_at - EARLY_S > self._clock()
        return stored.access_token if fresh and stored.access_token != refused else None

    def _ask(self, form: dict[str, str], company_id: str) -> Connection:
        pair = f"{self._settings.client_id}:{self._settings.client_secret}".encode()
        answer = exchange(
            "POST",
            self._url,
            headers={
                "authorization": f"Basic {base64.b64encode(pair).decode()}",
                "content-type": "application/x-www-form-urlencoded",
            },
            content=urlencode(form).encode(),
            timeout_s=self._timeout_s,
            transport=self._transport,
        )
        if answer.status != 200:
            raise _refusal(answer)
        with suppress(KeyError, TypeError, ValueError):
            return _connection(answer.data or {}, company_id, self._clock())
        raise AccountingProblem(SyncError.INVALID_ANSWER, http_status=answer.status)


def _refusal(answer: Answer) -> AccountingProblem:
    status = answer.status
    if status >= 500:
        return AccountingProblem(SyncError.SERVER_ERROR, http_status=status)
    if status == 429:
        return AccountingProblem(SyncError.RATE_LIMITED, http_status=status, wait_s=60)
    if 300 <= status <= 399:
        return AccountingProblem(SyncError.REDIRECTED, http_status=status)
    ended = (answer.data or {}).get("error") == "invalid_grant"
    error = SyncError.CONNECTION_ENDED if ended else SyncError.CLIENT_REFUSED
    return AccountingProblem(error, Then.PAUSE, http_status=status)


def _connection(data: dict[str, Any], company_id: str, now: float) -> Connection:
    access, refresh = data["access_token"], data["refresh_token"]
    if not (isinstance(access, str) and access and isinstance(refresh, str) and refresh):
        raise ValueError
    return Connection(
        company_id=company_id,
        access_token=access,
        refresh_token=refresh,
        expires_at=now + float(data["expires_in"]),
        refresh_expires_at=now + float(data["x_refresh_token_expires_in"]),
    )
