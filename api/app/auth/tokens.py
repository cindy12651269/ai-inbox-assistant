"""Verify a Supabase access token against the project's published keys (JWKS).

Every failure is a refusal. The token is never logged, and only its `sub` decides anything: who the
user may act for comes from the `members` table, never from anything else in the token.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from typing import Any

import jwt

ALGORITHMS = ("ES256", "RS256")
_KEY_TYPES = {"ES256": "EC", "RS256": "RSA"}
AUDIENCE = "authenticated"
CACHE_S = 600.0  # a key removed from the project stops working within this
MIN_REFETCH_S = 30.0  # however many unknown key ids arrive, one fetch per this long
FETCH_TIMEOUT_S = 5.0
MAX_JWKS_BYTES = 65_536
LEEWAY_S = 10  # how far this clock and Supabase's may disagree


class InvalidToken(Exception):
    """The token is not acceptable."""


class KeysUnavailable(Exception):
    """The keys could not be fetched, so nothing can be verified."""


def fetch_jwks(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_S) as response:  # an https URL from settings
        body = response.read(MAX_JWKS_BYTES + 1)
    if len(body) > MAX_JWKS_BYTES:
        raise ValueError("JWKS too large")
    return json.loads(body)


class TokenVerifier:
    def __init__(
        self,
        supabase_url: str,
        *,
        fetch: Callable[[str], dict[str, Any]] = fetch_jwks,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.issuer = f"{supabase_url.rstrip('/')}/auth/v1"
        self.jwks_url = f"{self.issuer}/.well-known/jwks.json"
        self._fetch, self._clock = fetch, clock
        self._lock = threading.Lock()
        self._keys: dict[str, tuple[str, Any]] = {}  # kid -> (algorithm, public key)
        self._fetched_at = float("-inf")
        self._tried_at = float("-inf")

    def user_id(self, token: str) -> uuid.UUID:
        """The verified `sub`. Raises InvalidToken or KeysUnavailable."""
        return self._verified(token)[0]

    def address(self, token: str) -> str | None:
        """The email address of the same verified token, for that user's own notices only (ADR 0047).
        It says nothing about who the user may act for. Raises like `user_id`."""
        email = self._verified(token)[1].get("email")
        return email if isinstance(email, str) else None

    def _verified(self, token: str) -> tuple[uuid.UUID, dict[str, Any]]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise InvalidToken("not a token") from None
        algorithm, kid = header.get("alg"), header.get("kid")
        if algorithm not in ALGORITHMS or not isinstance(kid, str):
            raise InvalidToken("algorithm or key id not accepted")
        key_algorithm, key = self._key(kid)
        if key_algorithm != algorithm:
            raise InvalidToken("the key is for another algorithm")
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=AUDIENCE,
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "sub", "iss", "aud"]},
            )
            return uuid.UUID(claims["sub"]), claims
        except (jwt.PyJWTError, ValueError, TypeError, AttributeError):
            raise InvalidToken("verification failed") from None

    def _key(self, kid: str) -> tuple[str, Any]:
        """From the cache while it is fresh; otherwise fetched, at most once per MIN_REFETCH_S. A
        stale key is never used, so a failed fetch refuses."""
        with self._lock:
            now = self._clock()
            if now - self._fetched_at < CACHE_S and kid in self._keys:
                return self._keys[kid]
            if now - self._tried_at >= MIN_REFETCH_S:
                self._tried_at = now
                try:
                    self._keys = _parse(self._fetch(self.jwks_url))
                except Exception:
                    raise KeysUnavailable("the signing keys could not be fetched") from None
                self._fetched_at = now
            if now - self._fetched_at >= CACHE_S:
                raise KeysUnavailable("the signing keys could not be fetched")
            if kid not in self._keys:
                raise InvalidToken("unknown key id")
            return self._keys[kid]


def _parse(document: dict[str, Any]) -> dict[str, tuple[str, Any]]:
    """The usable signing keys. An entry we cannot use is left out, never guessed at."""
    keys = {}
    for entry in document["keys"]:
        algorithm = entry.get("alg") or {"EC": "ES256", "RSA": "RS256"}.get(entry.get("kty"))
        if algorithm not in ALGORITHMS or entry.get("kty") != _KEY_TYPES[algorithm]:
            continue
        if entry.get("use", "sig") != "sig" or not isinstance(entry.get("kid"), str) or "d" in entry:
            continue
        try:
            keys[entry["kid"]] = (algorithm, jwt.PyJWK(entry, algorithm=algorithm).key)
        except jwt.PyJWTError:
            continue
    return keys
