"""Run OCR and field extraction on stored documents that have no extraction yet.

Usage: python -m app.cli.extract [--org ORG_ID] [--backend tesseract|vision]

`vision` uses the model chosen by LLM_PROVIDER. It is opt-in: run app.cli.eval_ocr on it first.
"""

from __future__ import annotations

import argparse
import sys

from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.domain.ocr import OcrUnavailable
from app.llm.base import LLMConfigError
from app.ocr.tesseract import TesseractBackend
from app.ocr.vision import make_vision_backend
from app.services.extraction import extract_new


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument("--backend", choices=("tesseract", "vision"), default="tesseract")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    try:
        backend = (
            make_vision_backend(settings)
            if args.backend == "vision"
            else TesseractBackend(psm=settings.tesseract_psm)
        )
    except LLMConfigError as exc:
        sys.exit(f"error: {exc}")
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        try:
            result = extract_new(session, backend, org_id=org_id)
        except OcrUnavailable as exc:
            sys.exit(f"error: {exc}")
    print(
        f"validated={result.validated} needs_review={result.needs_review}"
        f" skipped={result.skipped} failed={result.failed} given_up={result.given_up}"
    )


if __name__ == "__main__":
    main()
