"""Run the triage flow on every new stored message: classify, score urgency, draft, guardrail.

Usage: python -m app.cli.triage [--org ORG_ID] [--limit N]
"""

from __future__ import annotations

import argparse
from collections import Counter

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.flow.defaults import default_deps
from app.flow.state import FlowDeps
from app.llm.base import LLMConfigError
from app.llm.factory import describe
from app.retrieval.postgres import KnowledgeBaseError
from app.services.triage import TriageResult, triage_new


def summary(results: list[TriageResult]) -> str:
    counts = Counter(r.outcome for r in results)
    return (
        f"triaged={len(results)} drafted={counts['drafted']} needs_human={counts['needs_human']} "
        f"skipped={counts['skipped']} failed={counts['failed']} capped={counts['capped']}"
    )


def deps_or_exit(settings: Settings, sessions: sessionmaker[Session]) -> FlowDeps:
    """Build the flow deps, or exit with the config error as one line instead of a traceback."""
    try:
        return default_deps(settings, sessions=sessions)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--limit", type=int, default=None, help="at most N messages")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    deps = deps_or_exit(settings, factory)
    print(describe(deps.llm, settings))
    with factory() as session:
        bind_org(session, args.org or settings.default_org_id)
        try:
            results = triage_new(session, deps, org_id=args.org or settings.default_org_id, limit=args.limit)
        except KnowledgeBaseError as exc:
            raise SystemExit(f"error: {exc}") from None
    print(summary(results))


if __name__ == "__main__":
    main()
