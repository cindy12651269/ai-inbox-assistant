#!/usr/bin/env python3
"""Check a real Supabase sign-in against the review API, on this machine only (task 2.2).

Usage, from the repository root with Docker running:  api/.venv/bin/python scripts/check_sign_in.py

It asks for the project and a test user, makes a fresh database `inbox_auth` on the Compose
Postgres, runs the migrations and `create_org`, starts the API as `inbox_app` on a free port and
checks who gets in. The password and the token are never printed or saved. `inbox_auth` is dropped
at the end and `inbox_app` is left as it was.
"""

from __future__ import annotations

import base64
import getpass
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "api"
# The Compose database (docker-compose.yml), written out here so that nothing in the shell, such as
# a DATABASE_URL for another server, can point this script anywhere else.
HOST, PORT, OWNER, OWNER_PASSWORD = "127.0.0.1", 5432, "inbox", "inbox"
DATABASE, APP_ROLE, ORG = "inbox_auth", "inbox_app", "signin-check"
KEPT_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "NO_PROXY")
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy


def database_url(user: str, password: str) -> str:
    return f"postgresql+psycopg://{user}:{password}@{HOST}:{PORT}/{DATABASE}"


def ask() -> tuple[str, str, str, str, str]:
    if not sys.stdin.isatty():
        raise SystemExit("run this in a terminal: the password must not be piped or echoed")
    url = input("Supabase project URL (https://<ref>.supabase.co): ").strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.path or parts.query or parts.username:
        raise SystemExit("error: the project URL must be an https:// address with no path")
    key = input("Publishable key (sb_publishable_...): ").strip()
    if key.startswith("sb_secret_"):
        raise SystemExit("error: that is a secret key. Use the publishable key.")
    try:
        user_id = str(uuid.UUID(input("Test user's UID: ").strip()))
    except ValueError:
        raise SystemExit("error: the UID must be a UUID") from None
    email = input("Test user's email: ").strip()
    password = getpass.getpass("Test user's password (hidden): ")
    return url, key, user_id, email, password


def sign_in(url: str, key: str, user_id: str, email: str, password: str) -> str:
    """The user's access token. Errors name a status and a code, never what was sent or returned."""
    request = urllib.request.Request(
        f"{url}/auth/v1/token?grant_type=password",
        data=json.dumps({"email": email, "password": password}).encode(),
        headers={"apikey": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            token = json.load(response)["access_token"]
    except urllib.error.HTTPError as exc:
        try:
            code = str(json.load(exc).get("error_code", ""))
        except (ValueError, AttributeError):
            code = ""
        code = code if code.replace("_", "").isalpha() else "no code"
        raise SystemExit(f"error: Supabase refused the sign-in: HTTP {exc.code} ({code})") from None
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"error: could not sign in ({type(exc).__name__})") from None
    payload = token.split(".")[1]
    if json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("sub") != user_id:
        raise SystemExit("error: the UID is not the one of the user who signed in")
    return token


def tampered(token: str) -> str:
    """The same token with one character of its signature changed (not the last, whose spare bits
    can leave the signature as it was)."""
    head, payload, signature = token.split(".")
    return f"{head}.{payload}.{'B' if signature[0] == 'A' else 'A'}{signature[1:]}"


def admin() -> psycopg.Connection:
    return psycopg.connect(
        host=HOST, port=PORT, user=OWNER, password=OWNER_PASSWORD, dbname="postgres", autocommit=True
    )


def drop_database(conn: psycopg.Connection) -> None:
    conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DATABASE)))


def role_state(conn: psycopg.Connection) -> tuple[bool, str | None]:
    """(may log in, password hash). Roles belong to the whole server, so it is put back after."""
    row = conn.execute(
        "SELECT rolcanlogin, rolpassword FROM pg_authid WHERE rolname = %s", (APP_ROLE,)
    ).fetchone()
    return row or (False, None)  # not there yet: migration 0011 makes it NOLOGIN


def set_role(conn: psycopg.Connection, login: bool, password: str | None) -> None:
    conn.execute(
        sql.SQL("ALTER ROLE {} WITH {} PASSWORD {}").format(
            sql.Identifier(APP_ROLE), sql.SQL("LOGIN" if login else "NOLOGIN"), sql.Literal(password)
        )
    )


def run(args: list[str], env: dict[str, str]) -> None:
    done = subprocess.run([sys.executable, "-m", *args], cwd=API, env=env, capture_output=True, text=True)
    if done.returncode:
        print(done.stderr[-2000:], file=sys.stderr)  # local database, throwaway passwords only
        raise SystemExit(f"error: `{' '.join(args[:2])}` failed")


def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def status(url: str, headers: dict[str, str]) -> int:
    try:
        with LOCAL.open(urllib.request.Request(url, headers=headers), timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def wait_until_up(server: subprocess.Popen, base: str, log: str) -> None:
    for _ in range(60):
        if server.poll() is not None:
            break
        try:
            if status(f"{base}/health", {}) == 200:
                return
        except OSError:
            time.sleep(0.5)
    raise SystemExit(f"error: the API did not start; see {log}")


def check(env: dict[str, str], token: str) -> bool:
    port = free_port()
    base = f"http://{HOST}:{port}"
    checks = [
        ("200 with the token", 200, {"Authorization": f"Bearer {token}"}),
        ("401 without a token", 401, {}),
        ("401 with a tampered token", 401, {"Authorization": f"Bearer {tampered(token)}"}),
        ("401 with only the old dev headers", 401, {"X-Dev-Reviewer": "ana", "X-Dev-Org": ORG}),
    ]
    with tempfile.NamedTemporaryFile(prefix="check-sign-in-", suffix=".log", delete=False) as log:
        command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(port)]
        server = subprocess.Popen(command, cwd=API, env=env, stdout=log, stderr=log)
        try:
            wait_until_up(server, base, log.name)
            passed = True
            for name, expected, headers in checks:
                got = status(f"{base}/drafts", headers)
                passed &= got == expected
                print(f"{'PASS' if got == expected else 'FAIL'}  {name} (got {got})")
            if not passed:
                print(f"server log: {log.name}")
            return passed
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def main() -> None:
    for name in [n for n in os.environ if n.startswith("PG")]:
        del os.environ[name]  # libpq would follow these to another server
    url, key, user_id, email, password = ask()
    token = sign_in(url, key, user_id, email, password)
    del password

    if subprocess.run(["docker", "compose", "up", "-d", "--wait", "db"], cwd=ROOT).returncode:
        raise SystemExit("error: the local database did not start. Is Docker running?")
    base_env = {n: os.environ[n] for n in KEPT_ENV if n in os.environ}
    owner_url = database_url(OWNER, OWNER_PASSWORD)
    owner_env = {**base_env, "MIGRATION_DATABASE_URL": owner_url, "DATABASE_URL": owner_url}
    app_password = secrets.token_hex(24)
    app_env = {
        **base_env,
        "APP_ENV": "production",
        "DATABASE_URL": database_url(APP_ROLE, app_password),
        "SUPABASE_URL": url,
    }
    with admin() as conn:
        before = role_state(conn)
        drop_database(conn)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
        try:
            run(["alembic", "upgrade", "head"], owner_env)
            run(["app.cli.create_org", "--org", ORG, "--user-id", user_id], owner_env)
            set_role(conn, True, app_password)
            passed = check(app_env, token)
        finally:
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,)).fetchone():
                set_role(conn, *before)
            drop_database(conn)
    print("ALL PASS" if passed else "SOME CHECKS FAILED")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
