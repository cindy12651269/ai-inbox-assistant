"""Fill `audit_log.org_id` for rows written without it (migration 0010, ADR 0025).

Used by migrations, so it names tables and columns itself instead of importing the models: a later
model change must not change what an old migration does. It only ever sets `org_id` where it is
NULL, deletes nothing, and can be run again.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

MAX_ORG_ID = 64
# Actions that belong to no org by design (the demo's limits and expiry, ADR 0015).
SYSTEM_ACTIONS = frozenset({"demo.reserve", "demo.settle", "demo.purge", "demo.purge_failed"})
# entity "<kind>:<id>" -> the table that holds that object and its org_id.
ENTITY_TABLES = {
    "message": "messages",
    "draft": "drafts",
    "document": "documents",
    "extraction": "extractions",
    "task": "tasks",
    "memory": "contact_memories",
    "contact": "contacts",
    "kb_document": "kb_documents",
}

_audit = sa.table(
    "audit_log",
    sa.column("org_id", sa.String()),
    sa.column("action", sa.String()),
    sa.column("entity", sa.String()),
    sa.column("payload", sa.JSON().with_variant(postgresql.JSONB(), "postgresql")),
)


@dataclass(frozen=True)
class Report:
    """Rows still without an org, by action. Counts only."""

    system: dict[str, int]
    unresolved: dict[str, int]

    def lines(self) -> list[str]:
        def counts(rows: dict[str, int]) -> str:
            return ", ".join(f"{action}={n}" for action, n in sorted(rows.items())) or "none"

        return [
            f"audit_log rows with no org_id, system actions: {counts(self.system)}",
            f"audit_log rows with no org_id, UNRESOLVED: {counts(self.unresolved)}",
        ]


def backfill(conn: sa.Connection) -> Report:
    """From `payload.org_id` first, then from the object the row's `entity` names. System actions
    are left NULL even if something could be derived for them."""
    missing = sa.and_(_audit.c.org_id.is_(None), _audit.c.action.not_in(sorted(SYSTEM_ACTIONS)))

    named = _audit.c.payload["org_id"].as_string()
    conn.execute(
        sa.update(_audit).where(missing, sa.func.length(named).between(1, MAX_ORG_ID)).values(org_id=named)
    )

    # "org:<id>" names the org itself.
    org = sa.func.substr(_audit.c.entity, len("org:") + 1)
    conn.execute(
        sa.update(_audit)
        .where(missing, _audit.c.entity.like("org:%"), sa.func.length(org).between(1, MAX_ORG_ID))
        .values(org_id=org)
    )

    for kind, name in ENTITY_TABLES.items():
        owner = sa.table(name, sa.column("id", sa.Uuid()), sa.column("org_id", sa.String()))
        # Compared without hyphens: Postgres prints a uuid with them, SQLite stores it without.
        wanted = sa.literal(f"{kind}:") + sa.cast(owner.c.id, sa.String())
        conn.execute(
            sa.update(_audit)
            .where(missing, sa.func.replace(_audit.c.entity, "-", "") == sa.func.replace(wanted, "-", ""))
            .values(org_id=owner.c.org_id)
        )
    return remaining(conn)


def remaining(conn: sa.Connection) -> Report:
    query = (
        sa.select(_audit.c.action, sa.func.count()).where(_audit.c.org_id.is_(None)).group_by(_audit.c.action)
    )
    rows = {action: n for action, n in conn.execute(query)}
    return Report(
        system={a: n for a, n in rows.items() if a in SYSTEM_ACTIONS},
        unresolved={a: n for a, n in rows.items() if a not in SYSTEM_ACTIONS},
    )
