"""Run OCR and field extraction on stored documents that have no extraction yet.

Usage: python -m app.cli.extract [--org ORG_ID] [--backend tesseract|vision] [--cross-check]

`vision` uses the model chosen by LLM_PROVIDER. It is opt-in: run app.cli.eval_ocr on it first.
`--cross-check` reads with Tesseract and the vision model, and sends a document to review if they
disagree on any field (ADR 0024). It needs the vision model, so it cannot be combined with `--backend vision`.
"""

from __future__ import annotations

import argparse
import sys

from app.config import Settings
from app.db.org import bind_org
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
    parser.add_argument("--cross-check", action="store_true", help="also read with the vision model")
    args = parser.parse_args(argv)
    if args.cross_check and args.backend == "vision":
        sys.exit(
            "error: --cross-check reads with Tesseract and vision; do not combine it with --backend vision"
        )

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    second = None
    try:
        backend = (
            make_vision_backend(settings)
            if args.backend == "vision"
            else TesseractBackend(psm=settings.tesseract_psm)
        )
        if args.cross_check:
            second = make_vision_backend(settings)
    except LLMConfigError as exc:
        sys.exit(f"error: {exc}")
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    with factory() as session:
        bind_org(session, org_id)
        try:
            result = extract_new(
                session, backend, org_id=org_id, cross_check_with=second, push=settings.pushes(org_id)
            )
        except OcrUnavailable as exc:
            sys.exit(f"error: {exc}")
    print(
        f"validated={result.validated} needs_review={result.needs_review}"
        f" skipped={result.skipped} failed={result.failed} given_up={result.given_up}"
    )


if __name__ == "__main__":
    main()
