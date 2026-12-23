"""Manage an org's knowledge base: add or replace .md / .txt files, delete one by name, or search it.

Usage: python -m app.cli.kb [--org ORG_ID] ingest FILE...
       python -m app.cli.kb [--org ORG_ID] delete NAME
       python -m app.cli.kb [--org ORG_ID] search QUERY   (Postgres only)
"""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db.audit import record
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.kb import MAX_KB_FILE_BYTES, InvalidDocument
from app.llm.base import LLMConfigError
from app.llm.embeddings import Embedder, make_embedder
from app.retrieval.base import ModelCall
from app.retrieval.postgres import KnowledgeBaseError, PgKnowledgeBase
from app.services import kb


def read_limited(path: Path) -> bytes:
    """At most one byte over the limit, so a huge file is refused without being loaded."""
    with path.open("rb") as f:
        return f.read(MAX_KB_FILE_BYTES + 1)


def embedder_or_exit(settings: Settings) -> Embedder:
    try:
        return make_embedder(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None


def _search(factory: sessionmaker[Session], embedder: Embedder, org_id: str, query: str) -> None:
    """For trying out retrieval by hand. The model call is audited like any other."""

    def audit(call: ModelCall) -> None:
        refs = {"org_id": org_id, "purpose": "query", "inputs": 1, "valid": call.error is None}
        with factory() as session:
            bind_org(session, org_id)
            record(
                session,
                actor=kb.ACTOR,
                action="embedding.call",
                entity=f"org:{org_id}",
                model=call.model,
                tokens=call.tokens,
                cost_usd=call.cost_usd,
                latency_ms=call.latency_ms,
                refs={**refs, **({"error": call.error} if call.error else {})},
            )
            session.commit()

    try:
        passages = PgKnowledgeBase(factory, embedder).search(org_id, query, 3, on_call=audit)
    except KnowledgeBaseError as exc:
        raise SystemExit(f"error: {exc}") from None
    for p in passages:
        print(f"[{p.id}] {p.source}\n{p.text}\n")
    print(f"passages={len(passages)}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ingest").add_argument("files", nargs="+", type=Path)
    commands.add_parser("delete").add_argument("name")
    commands.add_parser("search").add_argument("query")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    embedder = None if args.command == "delete" else embedder_or_exit(settings)
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    if args.command == "search":
        _search(factory, embedder, org_id, args.query)
        return
    with factory() as session:
        bind_org(session, org_id)
        if embedder is None:
            try:
                print(f"deleted chunks={kb.delete_document(session, org_id=org_id, source=args.name)}")
            except kb.KbNotFound as exc:
                raise SystemExit(f"error: {exc}") from None
            return
        note = " (offline word-hashing baseline, not a model)" if embedder.is_baseline else ""
        print(f"embeddings={embedder.model}{note}")
        failed = 0
        # Files are numbered, not named, in errors: a refused name may be personal data.
        for number, path in enumerate(args.files, 1):
            try:
                result = kb.ingest(
                    session, embedder, org_id=org_id, source=path.name, content=read_limited(path)
                )
            except (InvalidDocument, kb.KbConflict) as exc:
                print(f"file {number}: error: {exc}")
                failed += 1
            except OSError as exc:
                print(f"file {number}: error: cannot read ({type(exc).__name__})")
                failed += 1
            else:
                print(f"{path.name}: {result.outcome} chunks={result.chunks}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
