"""Run the review API for the web app on this machine, with synthetic data (task 2.1).

Usage, from `api/` with Docker running:  python -m app.cli.local_web [--reset]

It uses its own database, `inbox_web`, on the Compose Postgres: it runs the migrations, adds your
Supabase test user as the owner of the org `local`, loads the synthetic inbox and reads its attachments
(needs Tesseract and Poppler) as the database owner, then serves the API on http://127.0.0.1:8000 as
`inbox_app`, with fake mail and the offline baseline models. Data is kept between runs; `--reset` drops
`inbox_web` and nothing else.

The variables for Stripe, the CRM, notices by email, QuickBooks and the voice agent (`PASSED_ENV`) are
passed to the API if your shell has them (docs/deploy.md).

It asks for the project URL and the user's UID, never for a password. Nothing is printed or saved
that would let anyone sign in: the database role gets a new random password on every start.
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from app.config import Settings

API_DIR = Path(__file__).resolve().parents[2]
DATABASE, APP_ROLE, ORG, ORG_NAME = "inbox_web", "inbox_app", "local", "Local test org"
# Passed on to the steps and the API. Nothing else from the shell is: no DATABASE_URL for another
# server, no model or mail settings, no keys.
KEPT_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "NO_PROXY")
# Test-mode billing, from your shell, for the API only; Settings refuses a live key.
STRIPE_ENV = ("STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "STRIPE_PRICE_PRO")
# For a hand test of the CRM sync. The API only queues; the worker makes the calls.
CRM_ENV = ("CRM_PROVIDER", "CRM_TOKEN", "CRM_ORG_ID")
# Notices by email: the API only queues them, a worker with --send-notices sends them.
NOTICE_ENV = ("RESEND_API_KEY", "NOTICE_FROM", "DIGEST_HOUR_UTC")
# Invoices: the API only queues them, a worker with --sync-invoices creates them.
QUICKBOOKS_ENV = (
    "QUICKBOOKS_CLIENT_ID",
    "QUICKBOOKS_CLIENT_SECRET",
    "QUICKBOOKS_COMPANY_ID",
    "QUICKBOOKS_ORG_ID",
)
# The voice agent's webhook, for a hand test through the gateway.
VOICE_ENV = ("GATEWAY_VAPI_SECRET", "VOICE_ORG_ID")
WEB_URL = "http://localhost:3000"
OFFLINE = {"MAIL_PROVIDER": "fake", "LLM_PROVIDER": "baseline", "EMBEDDING_PROVIDER": "baseline"}

PASSED_ENV = (*STRIPE_ENV, *CRM_ENV, *NOTICE_ENV, *QUICKBOOKS_ENV, *VOICE_ENV)


@dataclass(frozen=True)
class Server:
    """The Postgres server and its owner. The defaults are the Compose database, on this machine."""

    host: str = "127.0.0.1"
    port: int = 5432
    owner: str = "inbox"
    password: str = "inbox"  # the public development password in docker-compose.yml

    def url(self, user: str, password: str, database: str) -> str:
        return f"postgresql+psycopg://{user}:{password}@{self.host}:{self.port}/{database}"

    def admin(self) -> psycopg.Connection:
        return psycopg.connect(
            host=self.host,
            port=self.port,
            user=self.owner,
            password=self.password,
            dbname="postgres",
            autocommit=True,
        )


def base_env() -> dict[str, str]:
    return {name: os.environ[name] for name in KEPT_ENV if name in os.environ}


def parse_inputs(supabase_url: str, user_id: str) -> tuple[str, uuid.UUID]:
    """The project URL and the user's UID, or SystemExit."""
    try:
        url = Settings.from_env({"SUPABASE_URL": supabase_url}).supabase_url
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    if url is None:
        raise SystemExit("error: the Supabase project URL is needed")
    try:
        return url, uuid.UUID(user_id.strip())
    except ValueError:
        raise SystemExit("error: the user's UID must be a UUID") from None


def _step(args: list[str], env: dict[str, str]) -> None:
    done = subprocess.run([sys.executable, "-m", *args], cwd=API_DIR, env=env, capture_output=True, text=True)
    if done.returncode:
        print(done.stderr[-2000:], file=sys.stderr)  # a local database and synthetic data only
        raise SystemExit(f"error: `{' '.join(args[:2])}` failed")


def prepare(
    server: Server, supabase_url: str, user_id: uuid.UUID, *, reset: bool, database: str = DATABASE
) -> dict[str, str]:
    """Make the database ready and return the environment the API is to run with."""
    name = sql.Identifier(database)
    with server.admin() as conn:
        if reset:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(name))

    owner_url = server.url(server.owner, server.password, database)
    owner_env = {**base_env(), **OFFLINE, "MIGRATION_DATABASE_URL": owner_url, "DATABASE_URL": owner_url}
    _step(["alembic", "upgrade", "head"], owner_env)
    create = ["app.cli.create_org", "--org", ORG, "--name", ORG_NAME, "--role", "owner"]
    _step([*create, "--user-id", str(user_id)], owner_env)
    _step(["app.cli.seed_demo", "--org", ORG], owner_env)
    # Tesseract on the sample attachments; a document already read is not read again.
    _step(["app.cli.extract", "--org", ORG], owner_env)

    password = secrets.token_hex(24)
    with server.admin() as conn:
        # Hashed here, so the password itself is never in a statement the server could log.
        verifier = conn.pgconn.encrypt_password(password.encode(), APP_ROLE.encode(), b"scram-sha-256")
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(verifier.decode())
            )
        )
    return {
        **base_env(),
        **OFFLINE,
        # "production" makes the API refuse a role that row level security does not hold back.
        "APP_ENV": "production",
        "DATABASE_URL": server.url(APP_ROLE, password, database),
        "SUPABASE_URL": supabase_url,
        "APP_BASE_URL": WEB_URL,
        **{name: os.environ[name] for name in PASSED_ENV if name in os.environ},
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--reset", action="store_true", help=f"drop the local database {DATABASE} first")
    parser.add_argument("--supabase-url", help="asked for when left out")
    parser.add_argument("--user-id", help="your test user's UID; asked for when left out")
    args = parser.parse_args(argv)

    for variable in [n for n in os.environ if n.startswith("PG")]:
        del os.environ[variable]  # libpq would follow these to another server
    url, user_id = parse_inputs(
        args.supabase_url or input("Supabase project URL (https://<ref>.supabase.co): "),
        args.user_id or input("Test user's UID: "),
    )
    compose = ["docker", "compose", "up", "-d", "--wait", "db"]
    if subprocess.run(compose, cwd=API_DIR.parent).returncode:
        raise SystemExit("error: the local database did not start. Is Docker running?")
    env = prepare(Server(), url, user_id, reset=args.reset)
    ready = "API on http://127.0.0.1:8000 (Ctrl+C stops it). Start the web app in web/ with: npm run dev"
    print(ready, flush=True)  # execve would drop what is still buffered
    os.chdir(API_DIR)
    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"]
    os.execve(sys.executable, command, env)


if __name__ == "__main__":
    main()
