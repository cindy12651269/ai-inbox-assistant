"""The API and a stand-in for Supabase Auth, for the web app's browser tests (task 2.1).

Test only. It is started by Playwright (web/playwright.config.ts) and never deployed.

Usage, from `api/`:  python -m tests.e2e_server

It drops and remakes the database `inbox_e2e` (nothing else) on the Postgres of TEST_DATABASE_URL,
or the Compose one, seeds it as `local_web` does, and serves the real API with fake mail and the
baseline models. Tokens are signed with the test key and checked against it, so no Supabase project
is involved. The stand-in signs in the made-up users below and those who sign up while it runs.

The API's clock starts at 12:00 UTC today, so that quiet hours do not depend on when the tests run.
Two calls on the stand-in's port steer what a browser cannot:

    POST /test/fail-next  {"mode": "rejected" | "timeout_not_sent" | "timeout_after_send"}
    POST /test/advance    {"seconds": 700}     (negative goes back)
    POST /test/microsoft  {"email": "owner@example.com" | null}
    GET  /test/link?email=owner@example.com    (the link in the newest sign-in email, or null)
    POST /test/push       {"http_status": 500}   (one look of the worker that pushes extractions, with
                          a receiver that answers this; on a failure, every retry until it gives up)
    POST /test/crm        {"http_status": 500}   (the same for the worker that syncs the CRM, a fake one)

    POST /test/invoices   {"problem": null | "customer_name_taken" | "timeout" | "connection_ended"}
                          (the worker that creates invoices, with an accounting program in memory that
                          has this problem; after a timeout, every retry until it gives up)

The vision model is a stand-in that always proposes the same task (task 5.2).

Stripe is a stand-in too (tests/e2e_stripe.py), with made-up keys. These stand for what a person
does on Stripe's pages, and send the API the signed webhooks Stripe would:

    POST /test/stripe/pay     {"session": "cs_1"}
    POST /test/stripe/cancel  {"customer": "cus_1"}
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import uvicorn
from sqlalchemy.engine import make_url

from app.accounting.fake import FakeAccounting
from app.accounting.syncer import InvoiceSyncer
from app.api import deps
from app.api.billing import get_payments
from app.auth.tokens import TokenVerifier
from app.cli import local_web
from app.crm.fake import FakeCRMProvider
from app.crm.syncer import Syncer
from app.db.session import make_engine, make_sessionmaker
from app.domain.accounting import AccountingProblem, SyncError, Then
from app.domain.crm import MAX_ATTEMPTS as CRM_ATTEMPTS
from app.domain.crm import CrmError
from app.domain.extraction_push import MAX_ATTEMPTS, PushResult
from app.domain.screen import ReadBy
from app.llm.base import LLMResponse
from app.mail.fake import FAILURE_MODES
from app.ocr.screen import ScreenReader
from app.push.pusher import Pusher
from app.send import providers
from tests.e2e_stripe import ENV as STRIPE_STAND_IN
from tests.e2e_stripe import FakeStripe
from tests.signin import JWKS, SUPABASE, token

API_PORT, AUTH_PORT = 8100, 54321
DATABASE = "inbox_e2e"
PASSWORD = "e2e-only-password"  # made up, and known only to this stand-in
# With letters, as real UIDs have: the audit log takes an all-digit UUID for a phone number.
OWNER = uuid.UUID("e2e0a11c-0000-4000-8000-00000000000a")
REVIEWER = uuid.UUID("e2e0c0de-0000-4000-8000-00000000000c")  # same org, not an owner
USERS = {
    "owner@example.com": OWNER,
    "reviewer@example.com": REVIEWER,
    "stranger@example.com": uuid.UUID("e2e0b0b0-0000-4000-8000-00000000000b"),  # in no org
}


PASSWORDS = dict.fromkeys(USERS, PASSWORD)

# "Sign in with Microsoft": who Microsoft says it is (None: an account Supabase refuses), and the
# codes given out, each with its PKCE challenge.
MICROSOFT: dict[str, str | None] = {"email": "owner@example.com"}
CODES: dict[str, tuple[str, str]] = {}
LINKS: dict[str, str] = {}  # address -> the link that Supabase would have emailed
TOKENS: dict[str, tuple[str, str]] = {}  # the token in a link -> (PKCE challenge, address)


class FakeVision:
    """Answers only to a picture, so a test that gets its task has sent one."""

    model, is_baseline, identity = "e2e-vision", False, {"provider": "stand_in"}

    def complete(self, request) -> LLMResponse:
        assert request.images[0].startswith(b"\x89PNG")
        task = {"title": "Ask <b>Maria</b> about the quote", "urgency": "high"}
        return LLMResponse(json.dumps(task), self.model, 900, 20, None)


class Clock:
    offset = datetime.now(UTC).replace(hour=12, minute=0) - datetime.now(UTC)

    def now(self) -> datetime:
        return datetime.now(UTC) + self.offset


clock = Clock()
# The API only queues for it, and the stand-in below answers: nothing is ever sent there.
WEBHOOK = {
    "EXTRACTION_WEBHOOK_URL": "https://receiver.example/made-up",
    "EXTRACTION_WEBHOOK_SECRET": "whsec_" + base64.b64encode(b"made-up-key-for-tests-only-00000").decode(),
    "EXTRACTION_WEBHOOK_ORG_ID": local_web.ORG,
}

# The API only queues and shows a sync. The worker's step below uses the fake, so nobody calls HubSpot.
CRM = {"CRM_PROVIDER": "hubspot", "CRM_TOKEN": "made-up-and-never-used", "CRM_ORG_ID": local_web.ORG}
crm = FakeCRMProvider()


def sync_crm(http_status: int) -> None:
    """The real worker step, as inbox_app, like `push` below."""
    ahead = timedelta()
    crm.fail = [] if http_status == 200 else [CrmError(http_status=http_status)] * 1000
    syncer = Syncer(
        make_sessionmaker(make_engine(os.environ["DATABASE_URL"])),
        crm,
        org_id=local_web.ORG,
        now=lambda: clock.now() + ahead,
        log=lambda line: None,
    )
    for _ in range(CRM_ATTEMPTS + 1):  # once more: a sync that is tried again waits a minute
        while syncer.tick() == 0.0:
            pass
        ahead += timedelta(hours=16)  # longer than any pause


# The settings only: no worker runs there, so no notice is ever sent.
NOTICES = {
    "RESEND_API_KEY": "re_made_up_for_tests_only",
    "NOTICE_FROM": "AI Inbox <notices@example.com>",
    "DIGEST_HOUR_UTC": "8",
}

# The settings only, as above. The worker step below has an accounting program in memory.
QUICKBOOKS = {
    "QUICKBOOKS_CLIENT_ID": "madeUpForTestsOnly",
    "QUICKBOOKS_CLIENT_SECRET": "madeUpForTestsOnly",
    "QUICKBOOKS_COMPANY_ID": "1234567890",
    "QUICKBOOKS_ORG_ID": local_web.ORG,
}
accounting = FakeAccounting()


def sync_invoices(problem: str | None) -> None:
    """The real worker step, as inbox_app. Its clock runs ahead, so that no test waits for a retry."""
    ahead = timedelta()

    def before(step: str) -> None:
        if problem == "customer_name_taken" and step == "customer":
            raise AccountingProblem(SyncError.CUSTOMER_NAME_TAKEN, Then.STOP, http_status=400, refused=True)
        if problem == "timeout" and step == "create_invoice":
            raise AccountingProblem(SyncError.TIMEOUT)
        if problem == "connection_ended":
            raise AccountingProblem(SyncError.CONNECTION_ENDED, Then.PAUSE, http_status=401)

    accounting.before = before
    syncer = InvoiceSyncer(
        make_sessionmaker(make_engine(os.environ["DATABASE_URL"])),
        accounting,
        org_id=local_web.ORG,
        now=lambda: clock.now() + ahead,
        log=lambda line: None,
    )
    for _ in range(MAX_ATTEMPTS):
        while syncer.tick() == 0.0:
            pass
        ahead += timedelta(hours=16)  # longer than any pause


def push(http_status: int) -> None:
    """The real worker step, as inbox_app. Its clock runs ahead, so that no test waits for a retry."""
    ahead = timedelta()

    class Receiver:
        def deliver(self, event_id, body) -> PushResult:
            return PushResult(http_status=http_status)

    pusher = Pusher(
        make_sessionmaker(make_engine(os.environ["DATABASE_URL"])),
        Receiver(),
        org_id=local_web.ORG,
        now=lambda: clock.now() + ahead,
        log=lambda line: None,
    )
    for _ in range(MAX_ATTEMPTS):
        while pusher.tick() == 0.0:
            pass
        ahead += timedelta(hours=16)  # longer than any pause


stripe_stand_in = FakeStripe(f"http://127.0.0.1:{API_PORT}/billing/webhook")


def session(email: str) -> dict:
    user_id = USERS[email]
    return {
        "access_token": token(user_id, email=email),
        "refresh_token": f"e2e:{email}",
        "token_type": "bearer",
        "expires_in": 3600,
        "expires_at": int(time.time()) + 3600,
        "user": {"id": str(user_id), "email": email, "aud": "authenticated"},
    }


class Auth(BaseHTTPRequestHandler):
    """The calls the web app makes: sign-up (with "Confirm email" off), password sign-in, refresh,
    sign-out, the two of an OAuth sign-in with PKCE, and a link by email. And those that steer a test."""

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query).items()}
        if url.path == "/test/link":
            return self.answer(200, {"link": LINKS.get(query.get("email", ""))})
        if url.path == "/auth/v1/verify":  # the link in the email; it works once
            challenge, email = TOKENS.pop(query.get("token", ""), ("", None))
            if email is None:
                return self.back(query, {"error": "access_denied", "error_code": "otp_expired"})
            code = uuid.uuid4().hex
            CODES[code] = (challenge, email)
            return self.back(query, {"code": code})
        if url.path != "/auth/v1/authorize" or query.get("provider") != "azure":
            return self.answer(404)
        if query.get("code_challenge_method") != "s256" or "redirect_to" not in query:
            return self.answer(400)
        email = MICROSOFT["email"]
        if email is None:
            back = {"error": "access_denied", "error_code": "signup_disabled"}
        else:
            back = {"code": uuid.uuid4().hex}
            CODES[back["code"]] = (query["code_challenge"], email)
        self.back(query, back)

    def back(self, query: dict[str, str], back: dict[str, str]) -> None:
        self.send_response(302)
        self.send_header("Location", f"{query['redirect_to']}?{urlencode(back)}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if url.path == "/test/advance":
            clock.offset += timedelta(seconds=body["seconds"])
            return self.answer(204)
        if url.path == "/test/fail-next":
            if body.get("mode") not in FAILURE_MODES[:3]:  # not the one that kills the process
                return self.answer(422)
            providers._fake().fail_next = body["mode"]
            return self.answer(204)
        if url.path == "/test/push":
            push(int(body["http_status"]))
            return self.answer(204)
        if url.path == "/test/crm":
            sync_crm(int(body["http_status"]))
            return self.answer(204)
        if url.path == "/test/invoices":
            sync_invoices(body["problem"])
            return self.answer(204)
        if url.path == "/test/microsoft":
            MICROSOFT["email"] = body.get("email")
            return self.answer(204)
        if url.path == "/test/stripe/pay":
            stripe_stand_in.pay(body["session"])
            return self.answer(204)
        if url.path == "/test/stripe/cancel":
            stripe_stand_in.cancel(body["customer"])
            return self.answer(204)
        if url.path == "/auth/v1/logout":
            return self.answer(204)
        if url.path == "/auth/v1/otp":
            email = str(body.get("email", ""))
            if body.get("create_user") is not False or body.get("code_challenge_method") != "s256":
                return self.answer(400)
            if email not in USERS:
                return self.answer(422, {"error_code": "otp_disabled", "msg": "refused"})
            made, back = uuid.uuid4().hex, parse_qs(url.query)["redirect_to"][0]
            TOKENS[made] = (str(body["code_challenge"]), email)
            query = urlencode({"token": made, "type": "magiclink", "redirect_to": back})
            LINKS[email] = f"http://127.0.0.1:{AUTH_PORT}/auth/v1/verify?{query}"
            return self.answer(200, {})
        if url.path == "/auth/v1/signup":
            email = str(body.get("email", ""))
            if email in USERS:
                return self.answer(422, {"code": "user_already_exists", "msg": "refused"})
            USERS[email], PASSWORDS[email] = uuid.uuid4(), str(body.get("password", ""))
            return self.answer(200, session(email))
        if url.path != "/auth/v1/token":
            return self.answer(404)
        if parse_qs(url.query).get("grant_type") == ["pkce"]:
            challenge, email = CODES.pop(str(body.get("auth_code")), ("", None))  # used once
            digest = hashlib.sha256(str(body.get("code_verifier")).encode()).digest()
            if base64.urlsafe_b64encode(digest).decode().rstrip("=") != challenge:
                email = None
        elif parse_qs(url.query).get("grant_type") == ["refresh_token"]:
            email = str(body.get("refresh_token", "")).removeprefix("e2e:")
        else:
            email = body.get("email")
            if PASSWORDS.get(email) != body.get("password"):
                email = None
        if email not in USERS:
            return self.answer(400, {"error_code": "invalid_credentials", "msg": "refused"})
        self.answer(200, session(email))

    def answer(self, status: int, body: dict | None = None) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


def server() -> local_web.Server:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        return local_web.Server()
    pg = make_url(url)
    return local_web.Server(pg.host, pg.port or 5432, pg.username, pg.password)


def main() -> None:
    pg_server = server()
    env = local_web.prepare(pg_server, SUPABASE, OWNER, reset=True, database=DATABASE)
    owner_url = pg_server.url(pg_server.owner, pg_server.password, DATABASE)
    local_web._step(
        ["app.cli.create_org", "--org", local_web.ORG, "--user-id", str(REVIEWER), "--role", "reviewer"],
        {**local_web.base_env(), "MIGRATION_DATABASE_URL": owner_url},
    )
    for name in (*local_web.STRIPE_ENV, *local_web.NOTICE_ENV, *local_web.QUICKBOOKS_ENV):
        env.pop(name, None)  # the browser tests never call one of these
    env.update(STRIPE_STAND_IN)
    env.update(WEBHOOK)
    env.update(CRM)
    env.update(NOTICES)
    env.update(QUICKBOOKS)
    os.environ.clear()  # as the local script: nothing else from the shell reaches the API
    os.environ.update(env)

    from app.main import app  # reads the environment when imported

    verifier = TokenVerifier(SUPABASE, fetch=lambda url: JWKS)
    app.dependency_overrides[deps.get_verifier] = lambda: verifier
    app.dependency_overrides[deps.get_clock] = lambda: clock.now
    app.dependency_overrides[get_payments] = lambda: stripe_stand_in
    screen_reader = ScreenReader(FakeVision(), ReadBy("outside", "vision.example.com"))
    app.dependency_overrides[deps.get_screen_reader] = lambda: screen_reader
    auth = ThreadingHTTPServer(("127.0.0.1", AUTH_PORT), Auth)
    threading.Thread(target=auth.serve_forever, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="warning")


if __name__ == "__main__":
    main()
