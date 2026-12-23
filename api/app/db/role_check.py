"""Refuse to run in production as a database role that row level security does not hold back
(ADR 0025). Run by `start.sh` before any migration, and again by the app when it starts.

Nothing here may print the URL or anything from it.
"""

from __future__ import annotations

from sqlalchemy import Connection, create_engine, text

from app.db.session import database_url

# `session_user` is who logged in: it can SET ROLE to every role it is a member of, whatever role
# the connection starts in. MEMBER counts every membership, direct or not.
_CHECKS = (
    (
        "is, or can become, a superuser",
        "SELECT count(*) FROM pg_roles WHERE rolsuper AND pg_has_role(session_user, oid, 'MEMBER')",
    ),
    (
        "has, or can switch to a role with, BYPASSRLS",
        "SELECT count(*) FROM pg_roles WHERE rolbypassrls AND pg_has_role(session_user, oid, 'MEMBER')",
    ),
    (
        "owns, or belongs to the owner of, a table in public",
        "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relkind IN ('r', 'p') AND pg_has_role(session_user, relowner, 'MEMBER')",
    ),
)


class UnsafeRole(RuntimeError):
    """The message is safe to print: it holds no part of the URL."""


def role_problems(conn: Connection) -> list[str]:
    return [problem for problem, query in _CHECKS if conn.execute(text(query)).scalar_one()]


def require_safe_role(url: str | None) -> None:
    if not url:
        raise UnsafeRole("DATABASE_URL is not set")
    try:
        engine = create_engine(database_url(url), hide_parameters=True)
        try:
            if engine.dialect.name != "postgresql":
                raise UnsafeRole("production needs Postgres")
            with engine.connect() as conn:
                problems = role_problems(conn)
        finally:
            engine.dispose()
    except UnsafeRole:
        raise
    except Exception as exc:
        # The driver's message can repeat parts of the URL: the type only.
        raise UnsafeRole(f"the role could not be checked ({type(exc).__name__})") from None
    if problems:
        raise UnsafeRole(f"the role in DATABASE_URL {'; '.join(problems)}")
