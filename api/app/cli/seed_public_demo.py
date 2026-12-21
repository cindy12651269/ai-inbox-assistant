"""Prepare the public demo: its knowledge base and sample attachments. Safe to run on every start.

Usage: python -m app.cli.seed_public_demo   (after `alembic upgrade head`; needs Tesseract)
"""

from __future__ import annotations

from app.cli.kb import embedder_or_exit
from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.ocr.tesseract import TesseractBackend
from app.services.demo_app import seed_shared


def main() -> None:
    settings = Settings.from_env()
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        files, attachments = seed_shared(
            session, embedder_or_exit(settings), TesseractBackend(psm=settings.tesseract_psm)
        )
    print(f"kb_documents={files} sample_attachments={attachments}")


if __name__ == "__main__":
    main()
