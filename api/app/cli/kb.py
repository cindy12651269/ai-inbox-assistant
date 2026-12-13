"""Manage an org's knowledge base: add or replace .md / .txt files, or delete one by name.

Usage: python -m app.cli.kb [--org ORG_ID] ingest FILE...
       python -m app.cli.kb [--org ORG_ID] delete NAME
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.domain.kb import MAX_KB_FILE_BYTES, InvalidDocument
from app.llm.base import LLMConfigError
from app.llm.embeddings import Embedder, make_embedder
from app.services import kb


def read_limited(path: Path) -> bytes:
    """At most one byte over the limit, so a huge file is refused without being loaded."""
    with path.open("rb") as f:
        return f.read(MAX_KB_FILE_BYTES + 1)


def _embedder_or_exit(settings: Settings) -> Embedder:
    try:
        return make_embedder(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ingest").add_argument("files", nargs="+", type=Path)
    commands.add_parser("delete").add_argument("name")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    embedder = _embedder_or_exit(settings) if args.command == "ingest" else None
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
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
