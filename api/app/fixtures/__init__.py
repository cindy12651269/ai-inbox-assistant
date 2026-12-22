"""Synthetic documents shipped with the app, so tests, the demo seed and the evals share them.

The PDFs and `gold.json` (the right answers) are written by `python -m app.cli.make_documents`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DOCUMENTS_DIR = Path(__file__).resolve().parent / "documents"


def document_bytes(name: str) -> bytes:
    return (DOCUMENTS_DIR / name).read_bytes()


def gold() -> dict[str, dict[str, Any]]:
    """File name -> {"doc_type", "fields"}."""
    return json.loads((DOCUMENTS_DIR / "gold.json").read_text())


OCR_EVAL_DIR = DOCUMENTS_DIR.parent / "ocr_eval"


def ocr_eval_cases() -> dict[str, tuple[bytes, dict[str, Any]]]:
    """The five documents plus the wider sample (`make_documents.EXTRA_SPECS`): name -> (bytes, gold)."""
    cases = {name: (document_bytes(name), expected) for name, expected in gold().items()}
    for name, expected in json.loads((OCR_EVAL_DIR / "gold.json").read_text()).items():
        cases[name] = ((OCR_EVAL_DIR / name).read_bytes(), expected)
    return cases


# The synthetic demo knowledge base, ingested by `seed_demo`.
KB_DIR = DOCUMENTS_DIR.parent / "kb"
