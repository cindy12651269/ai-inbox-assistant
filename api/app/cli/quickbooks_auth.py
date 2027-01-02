"""Connect one QuickBooks Online sandbox company, by hand, on this computer (ADR 0048).

Prints the address of Intuit's sign-in page, waits for the browser to come back to this computer, and
stores the tokens in api/.secrets for the owner of the file only. Nothing else can connect: no page
and no route does.

Usage:
    python -m app.cli.quickbooks_auth           # connect, or connect again
    python -m app.cli.quickbooks_auth --check   # say whether there is a connection, never a token

Needs the QUICKBOOKS_* settings, and the redirect address http://localhost:8765/callback in the
settings of the Intuit app.
"""

from __future__ import annotations

import argparse
import hmac
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

from app.accounting.quickbooks_auth import (
    REDIRECT_PORT,
    REDIRECT_URI,
    Connection,
    TokenSource,
    authorize_url,
)
from app.config import QuickBooksSettings, Settings
from app.domain.accounting import AccountingProblem

WAIT_S = 600.0
DONE = "Done. You can close this page and go back to the terminal."
NOT_THIS = "This is not the answer that the command in the terminal is waiting for."


class AuthError(RuntimeError):
    pass


def _listener(state: str) -> HTTPServer:
    """Answers on this computer only. It keeps one answer: the first that has our state."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 5  # a connection that says nothing holds nobody up

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            query = {name: values[0] for name, values in parse_qs(url.query).items()}
            ours = url.path == "/callback" and hmac.compare_digest(
                query.get("state", "").encode(), state.encode()
            )
            if ours and self.server.answer is None:
                self.server.answer = query
            text = (DONE if ours else NOT_THIS).encode()
            self.send_response(200 if ours else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(text)

        def log_message(self, *args) -> None:
            pass  # the request line holds the code

    server = HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    server.answer = None
    server.timeout = 1.0
    return server


def connect(
    settings: QuickBooksSettings,
    tokens: TokenSource,
    *,
    say: Callable[[str], None],
    wait_s: float = WAIT_S,
) -> None:
    state = secrets.token_urlsafe(32)
    try:
        server = _listener(state)
    except OSError:
        raise AuthError(f"port {REDIRECT_PORT} is in use; stop what uses it and try again") from None
    with server:
        say("Open this address, sign in to Intuit and choose the sandbox company:")
        say(authorize_url(settings.client_id, state))
        say(f"Waiting for the answer at {REDIRECT_URI} ...")
        until = time.monotonic() + wait_s
        while server.answer is None:
            if time.monotonic() >= until:
                raise AuthError("no answer came in time; start again")
            server.handle_request()
        answer = server.answer
    if "error" in answer or not answer.get("code"):
        raise AuthError("the connection was not allowed")
    if answer.get("realmId") != settings.company_id:
        raise AuthError("another company was chosen than QUICKBOOKS_COMPANY_ID; nothing was stored")
    tokens.connect(answer["code"], settings.company_id)


def check(settings: QuickBooksSettings, tokens: TokenSource) -> str:
    tokens.access_token()
    stored = Connection.load(settings.token_path)
    ends = datetime.fromtimestamp(stored.refresh_expires_at, UTC).date()
    return f"connected; without any use it ends on {ends}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="test the stored connection and exit")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if settings.demo_mode:
        raise SystemExit("error: refused with DEMO_MODE=true: the demo has no connection")
    if settings.quickbooks is None:
        raise SystemExit("error: the QUICKBOOKS_* settings are not set")
    tokens = TokenSource(settings.quickbooks)
    try:
        if args.check:
            print(check(settings.quickbooks, tokens))
            return
        connect(settings.quickbooks, tokens, say=partial(print, flush=True))
    except AuthError as exc:
        raise SystemExit(f"error: {exc}") from None
    except AccountingProblem as problem:
        raise SystemExit(f"error: {problem.error.value}") from None
    print("connected; the tokens are in api/.secrets, for you only")


if __name__ == "__main__":
    main()
