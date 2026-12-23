"""The documents suite of `app.cli.eval`: Tesseract, and a local vision model if one is configured.

Reading, validation and scoring are the OCR eval's (`app.cli.eval_ocr`, ADR 0010).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.cli.eval_ocr import Audit, evaluate, no_audit
from app.db.org import bind_org
from app.domain.eval_run import Call, Result, fingerprint, is_finished
from app.domain.ocr import ModelCall, OcrBackend
from app.fixtures import document_bytes, gold
from app.services.extraction import record_model_call

SUITE = "documents"
Cases = Mapping[str, tuple[bytes, Mapping[str, Any]]]


def load(evals: Path) -> Cases:
    """The five fixture PDFs, then the ten of `evals/documents`."""
    extra = json.loads((evals / "documents" / "gold.json").read_text())
    cases = {name: (document_bytes(name), expected) for name, expected in gold().items()}
    return cases | {
        name: ((evals / "documents" / name).read_bytes(), expected) for name, expected in extra.items()
    }


def groups(evals: Path) -> dict[str, str]:
    """File name -> where the case comes from, for the report."""
    extra = json.loads((evals / "documents" / "gold.json").read_text())
    scans = ("-scan.pdf", "-lowres.pdf", "-poor.pdf")
    return {name: "fixture (used to build OCR)" for name in gold()} | {
        name: "new scan" if name.endswith(scans) else "new text PDF" for name in extra
    }


def auditor(runner, entity: str) -> Audit:
    """One `llm.call` audit row per model call, committed at once."""

    def audit(name: str, call: ModelCall) -> None:
        with runner.sessions() as session:
            bind_org(session, "eval")
            record_model_call(session, call, entity=f"{entity}/{name}", org_id="eval")
            session.commit()

    return audit


def run_documents(runner, backend: OcrBackend, evals: Path, *, is_model: bool) -> str | None:
    """A model's finished documents are skipped; Tesseract is free and reads them all again.
    Returns why the backend cannot run, if it cannot."""
    audit = auditor(runner, "eval:documents") if is_model else no_audit
    for name, (content, expected) in load(evals).items():
        mark = fingerprint(backend.name, content.hex(), expected)
        if is_model and is_finished(runner.store.results(SUITE), backend.name, name, mark):
            continue
        report = evaluate(backend.name, backend, audit, {name: (content, expected)})
        if report.skipped is not None:
            return report.skipped
        score = report.documents[0]
        runner.store.save(
            SUITE,
            Result(
                backend=backend.name,
                case_id=name,
                fingerprint=mark,
                at=datetime.now(UTC),
                commit=runner.commit,
                output={
                    "wrong": list(score.wrong),
                    "validated": score.validated,
                    "failed": score.failed,
                    "issues": list(score.issues),
                    "latency_ms": score.latency_ms,
                },
                calls=tuple(
                    Call(
                        step="vision_ocr",
                        input_tokens=c.input_tokens,
                        output_tokens=c.output_tokens,
                        latency_ms=c.latency_ms,
                    )
                    for c in score.calls
                ),
            ),
        )
    return None
