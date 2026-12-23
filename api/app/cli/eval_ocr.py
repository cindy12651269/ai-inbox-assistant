"""Compare the OCR backends on the synthetic PDFs, print a table for each and write evals/ocr.md.

Usage: python -m app.cli.eval_ocr [--out PATH]

When the vision model ran, a third section shows the cross-check of both backends (ADR 0024), built
from the same readings (no second model call).

Tesseract always runs if it is installed. A vision model runs only if LLM_PROVIDER chooses it
(ollama needs OLLAMA_VISION_MODEL), and only with DATABASE_URL, because every model call writes an
audit row. A backend that cannot run is listed as skipped. Exit code 1 if any wrong value skipped
review, or if a backend that ran gave no result for any document.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import AuditLog
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.documents import PDF
from app.domain.ocr import ModelCall, OcrBackend, OcrResult, OcrUnavailable, OnCall, ignore_call
from app.domain.ocr_eval import BackendReport, DocumentScore, failed_document, render_report, score_document
from app.fixtures import ocr_eval_cases
from app.llm.base import LLMConfigError
from app.ocr.errors import error_detail
from app.ocr.tesseract import TesseractBackend
from app.ocr.vision import make_vision_backend
from app.services.extraction import read_document, record_model_call

DEFAULT_OUT = Path(__file__).resolve().parents[3] / "evals" / "ocr.md"
ORG_ID = "eval"

# Called with the document name and each model call, as soon as the call ends.
Audit = Callable[[str, ModelCall], None]


def no_audit(name: str, call: ModelCall) -> None:
    """For a backend that makes no model call."""


class Memo:
    """Remembers what a backend read (or why it could not), and replays it, so the cross-check section
    does not call the model a second time. Replayed calls are not audited again."""

    def __init__(self, backend: OcrBackend) -> None:
        self.name = backend.name
        self._backend = backend
        self._seen: dict[bytes, tuple[OcrResult | Exception, list[ModelCall]]] = {}

    def read(self, content: bytes, content_type: str, on_call: OnCall = ignore_call) -> OcrResult:
        if content in self._seen:
            outcome, calls = self._seen[content]
            for call in calls:
                on_call(call)  # so the report still counts them; they are not audited again
        else:
            calls = []

            def keep(call: ModelCall) -> None:
                calls.append(call)
                on_call(call)

            try:
                outcome = self._backend.read(content, content_type, keep)
            except Exception as exc:
                outcome = exc
            self._seen[content] = (outcome, calls)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def evaluate(
    label: str,
    backend: OcrBackend,
    audit: Audit = no_audit,
    cases: Mapping[str, tuple[bytes, Mapping[str, Any]]] | None = None,  # default: all OCR eval documents
    cross_check_with: OcrBackend | None = None,
) -> BackendReport:
    """Skipped only if the first document finds the backend unavailable. A later failure counts as
    errors, so a wrong value that was already seen is never hidden behind "skipped"."""
    scores: list[DocumentScore] = []
    if cases is None:
        cases = ocr_eval_cases()
    for name, (content, expected) in cases.items():
        calls: list[ModelCall] = []

        def on_call(call: ModelCall, name: str = name, calls: list[ModelCall] = calls) -> None:
            calls.append(call)
            audit(name, call)

        started = time.monotonic()
        try:
            reading = read_document(backend, content, PDF, on_call, cross_check_with)
        except SQLAlchemyError:
            raise  # the audit row was not written: stop, do not call the model again
        except Exception as exc:
            if isinstance(exc, OcrUnavailable) and not scores:
                return BackendReport(label, skipped=str(exc))
            # `error_detail`: the type, plus status and masked text for an HTTP error only.
            scores.append(
                failed_document(name, error_detail(exc), latency_ms=_ms(started), calls=tuple(calls))
            )
            continue
        scores.append(
            score_document(
                name,
                reading.parsed,
                reading.status,
                reading.issues,
                expected,
                latency_ms=_ms(started),
                calls=tuple(calls),
            )
        )
    return BackendReport(label, tuple(scores))


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _evaluate_vision(
    provider: str, settings: Settings, tesseract: OcrBackend, report_cross: list[BackendReport]
) -> BackendReport:
    """The report of the vision model of `provider`. If it ran, the cross-check report is appended to
    `report_cross`, from the same readings."""
    label = f"Vision LLM ({provider})"
    if settings.llm_provider != provider.lower():
        return BackendReport(label, skipped=f"LLM_PROVIDER is not {provider.lower()}")
    try:
        backend = Memo(make_vision_backend(settings))
    except LLMConfigError as exc:
        return BackendReport(label, skipped=str(exc))
    label = f"{label}: {backend.name.removeprefix('vision ')}"
    if not settings.database_url:
        return BackendReport(label, skipped="DATABASE_URL is not set (model calls must be audited)")
    engine = make_engine(settings.database_url)
    try:
        with make_sessionmaker(engine)() as session:
            bind_org(session, ORG_ID)
            try:
                session.execute(select(AuditLog.id).limit(1))
                session.rollback()
            except SQLAlchemyError:
                return BackendReport(
                    label, skipped="the audit database is not reachable or not migrated (DATABASE_URL)"
                )
            report = evaluate(label, backend, _auditor(session))
            if report.skipped is None:
                cross = evaluate(
                    f"Cross-check: {tesseract.name} + {backend.name}", tesseract, cross_check_with=backend
                )
                report_cross.append(cross)
            return report
    finally:
        engine.dispose()


def _auditor(session: Session) -> Audit:
    def audit(name: str, call: ModelCall) -> None:
        record_model_call(session, call, entity=f"eval:ocr/{name}", org_id=ORG_ID)
        session.commit()

    return audit


def run(settings: Settings) -> list[BackendReport]:
    tesseract = TesseractBackend(psm=settings.tesseract_psm)
    cross: list[BackendReport] = []
    reports = [
        evaluate("Tesseract", tesseract),
        _evaluate_vision("Ollama", settings, tesseract, cross),
        _evaluate_vision("OpenAI", settings, tesseract, cross),
    ]
    return [*reports, *cross]


def finish(reports: Sequence[BackendReport], out: Path) -> int:
    """Print and write the report, then return the exit code."""
    previous = out.read_text() if out.exists() else ""
    text = render_report(reports, date=date.today().isoformat(), previous=previous)
    print(text)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"written to {out}")
    return 0 if all(r.passed for r in reports) else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    if code := finish(run(Settings.from_env()), args.out):
        sys.exit(code)


if __name__ == "__main__":
    main()
