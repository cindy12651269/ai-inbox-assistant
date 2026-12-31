"""Run the v1 evaluation and render evals/report.md (task 1.10, ADR 0016).

Each finished case is saved at once, and a later run skips it unless its input, prompts or model
changed. A real model runs only if LLM_PROVIDER chooses one, and needs DATABASE_URL, because every
call writes an audit row. Its calls are spaced (--min-interval), and after a rate-limit refusal the
eval waits the provider's retry-after and calls once more. It stops before the token budget of the
last 24 hours is exceeded, at --max-requests calls in one run, and on any other failed call; run it
again to continue. It ends by saying what is left, e.g. "citation: 4 cases left" or
"citation COMPLETE". The keyword baseline always runs.

The retrieval and citation suites need Postgres with pgvector (DATABASE_URL, migrated), and are
skipped without it. EMBEDDING_PROVIDER=ollama adds a real embedding model to the hashing baseline.

The documents suite runs Tesseract, and the Ollama vision model if OLLAMA_VISION_MODEL is set
(whatever LLM_PROVIDER says; it needs DATABASE_URL).

Usage: python -m app.cli.eval [--suite classification|retrieval|citation|documents|all] [--token-budget N]
       [--min-interval SECONDS] [--max-requests N] [--report-only]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.cli import eval_documents, eval_retrieval
from app.cli.eval_pacing import (
    MAX_REQUESTS,
    MIN_INTERVAL_S,
    PacedLLM,
    Pacer,
    RequestCapReached,
    retry_after,
)
from app.config import Settings
from app.db.audit import record
from app.db.org import bind_org
from app.db.session import make_engine, make_sessionmaker
from app.domain.eval_cases import ClassificationCase, parse_jsonl
from app.domain.eval_report import (
    choose_threshold,
    render,
    render_citation,
    render_classification,
    render_documents,
    render_retrieval,
)
from app.domain.eval_run import Call, Result, Spend, fingerprint, is_finished, upsert, within_budget
from app.domain.triage import Classification, Urgency
from app.flow import prompts
from app.flow.graph import llm_step
from app.flow.state import AuditBuffer, FlowDeps, MessageView
from app.llm.base import LLMConfigError, LLMProvider, LLMRateLimited, LLMRequest
from app.llm.embeddings import Embedder, HashingEmbedder, make_embedder
from app.llm.factory import make_llm
from app.llm.keyword import KeywordLLM
from app.ocr.tesseract import TesseractBackend
from app.ocr.vision import make_vision_backend
from app.retrieval.stub import EmptyContactMemory

EVALS_DIR = Path(__file__).resolve().parents[3] / "evals"
ORG_ID = "eval"
SENDER = "customer@example.com"
DAILY_BUDGET = 60_000  # the live demo shares the account
CASE_RESERVE = 2_500  # the largest measured email, three calls (ADR 0015)
SUITES = ("classification", "retrieval", "citation", "documents")


class StopRun(RuntimeError):
    """The batch cannot go on; what is finished is saved."""


def stop_reason(case_id: str, exc: Exception) -> StopRun:
    if isinstance(exc, RequestCapReached):
        return StopRun("--max-requests reached during a retry")
    if isinstance(exc, LLMRateLimited):
        return StopRun(
            f"{case_id}: the provider's rate limit (429); it asks to wait {retry_after(exc):.0f} s"
        )
    return StopRun(f"{case_id}: the call failed ({type(exc).__name__})")


class Store:
    """The result files. Written after every case, through a temporary file."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _read[T: BaseModel](self, name: str, model: type[T]) -> list[T]:
        path = self.directory / f"{name}.json"
        return [model.model_validate(r) for r in json.loads(path.read_text())] if path.exists() else []

    def _write(self, name: str, rows: Sequence[BaseModel]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{name}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps([r.model_dump(mode="json") for r in rows], indent=1) + "\n")
        temporary.replace(path)

    def results(self, suite: str) -> list[Result]:
        return self._read(suite, Result)

    def save(self, suite: str, result: Result) -> None:
        self._write(suite, upsert(self.results(suite), result))

    def spend(self) -> list[Spend]:
        return self._read("spend", Spend)

    def spent(self, tokens: int) -> None:
        self._write("spend", [*self.spend(), Spend(at=datetime.now(UTC), tokens=tokens)])


class Runner:
    """Runs one backend: the budget, the pacing of its calls and the audit rows."""

    def __init__(
        self,
        llm: LLMProvider,
        settings: Settings,
        store: Store,
        sessions: sessionmaker[Session] | None,
        *,
        budget: int = DAILY_BUDGET,
        pacer: Pacer | None = None,
    ) -> None:
        self.settings, self.store, self.sessions, self.budget = settings, store, sessions, budget
        self.pacer = pacer or Pacer(0)
        self.llm = llm if llm.is_baseline else PacedLLM(llm, self.pacer, self._refused)
        self.left: int | None = None  # cases of the last suite still to run
        self.commit = _commit()

    def _refused(self, request: LLMRequest) -> None:
        """The audit row of a call the provider refused. It used no tokens."""
        if self.sessions is None:
            return
        with self.sessions() as session:
            bind_org(session, ORG_ID)
            record(
                session,
                actor="system:eval",
                action="llm.call",
                entity="eval:rate-limit",
                model=self.llm.model,
                refs={
                    "org_id": ORG_ID,
                    "step": request.task,
                    "provider": self.llm.identity.get("provider"),
                    "valid": False,
                    "error": LLMRateLimited.__name__,
                },
            )
            session.commit()

    def mark(self, *parts: object) -> str:
        """The fingerprint of a case for this backend and its settings."""
        s = self.settings
        config = (
            None
            if self.llm.is_baseline
            else (s.llm_reasoning_effort, s.llm_max_output_tokens, s.llm_provider)
        )
        return fingerprint(self.llm.model, config, *parts)

    def before_case(self, calls: int) -> None:
        """Stop here rather than start a case of `calls` requests that cannot finish."""
        if self.llm.is_baseline:
            return
        if not self.pacer.has_room(calls):
            raise StopRun(f"--max-requests {self.pacer.max_requests} reached")
        if not within_budget(self.store.spend(), datetime.now(UTC), budget=self.budget, reserve=CASE_RESERVE):
            raise StopRun(f"the budget of {self.budget} tokens in 24 hours is used up")

    def deps(self, **kwargs: Any) -> FlowDeps:
        return FlowDeps(
            llm=self.llm,
            memory=EmptyContactMemory(),
            max_output_tokens=self.settings.llm_max_output_tokens,
            llm_max_attempts=1,  # one call per case: retries would change the eval's budget and results
            actor="system:eval",
            **kwargs,
        )

    def finish_calls(self, audit: AuditBuffer) -> tuple[Call, ...]:
        """Write the audit rows and the spend of the buffered calls, and empty the buffer."""
        calls = []
        for entry in audit.entries:
            if entry["action"] != "llm.call":
                continue
            refs = entry["refs"]
            calls.append(
                Call(
                    step=refs["step"],
                    input_tokens=refs.get("input_tokens"),
                    output_tokens=refs.get("output_tokens"),
                    latency_ms=entry["latency_ms"],
                )
            )
            if not self.llm.is_baseline and refs.get("error") != LLMRateLimited.__name__:
                # A call that failed reports no usage but may have used some; a refused one did not.
                self.store.spent(entry.get("tokens") or CASE_RESERVE)
        if self.sessions is not None:
            with self.sessions() as session:
                for entry in audit.entries:
                    bind_org(session, entry["refs"]["org_id"])
                    record(session, **entry)
                session.commit()
        audit.entries.clear()
        return tuple(calls)


def run_classification(runner: Runner, cases: Sequence[ClassificationCase]) -> None:
    """The flow's first two steps on each email. An unusable reply is a wrong answer; a failed call
    stops the batch and leaves the case unfinished."""
    deps = runner.deps(kb=None)
    done = runner.store.results("classification")
    pending = []
    for case in cases:
        view = MessageView(uuid.uuid4(), ORG_ID, SENDER, case.subject, case.body)
        mark = runner.mark(prompts.CLASSIFY_SYSTEM, prompts.URGENCY_SYSTEM, prompts.email_section(view))
        if not is_finished(done, runner.llm.model, case.id, mark):
            pending.append((case, view, mark))
    runner.left = len(pending)
    for case, view, mark in pending:
        runner.before_case(2)
        audit = AuditBuffer()
        state = {"message": view}
        output, error = None, None
        try:
            found, error, _ = llm_step(
                deps,
                audit,
                state,
                step="classify",
                system=prompts.CLASSIFY_SYSTEM,
                prompt=prompts.classify_prompt(view),
                schema=Classification,
            )
            if found:
                output = {"category": found.category.value}
                level, error, _ = llm_step(
                    deps,
                    audit,
                    state,
                    step="urgency",
                    system=prompts.URGENCY_SYSTEM,
                    prompt=prompts.urgency_prompt(view, found),
                    schema=Urgency,
                )
                if level:
                    output["urgency"] = level.level.value
        except Exception as exc:
            runner.finish_calls(audit)
            raise stop_reason(case.id, exc) from exc
        runner.store.save(
            "classification",
            Result(
                backend=runner.llm.model,
                case_id=case.id,
                fingerprint=mark,
                at=datetime.now(UTC),
                commit=runner.commit,
                output=output,
                calls=runner.finish_calls(audit),
                error=error,
            ),
        )
        runner.left -= 1


def outcome(suite: str, runner: Runner) -> str:
    """COMPLETE is only said of a real model, so that a run without one cannot look finished."""
    if runner.left is None:
        return f"{suite}: not run"
    if runner.left:
        baseline = " (keyword baseline; no real model ran)" if runner.llm.is_baseline else ""
        return f"{suite}: {runner.left} cases left{baseline}"
    if runner.llm.is_baseline:
        return f"{suite}: {runner.llm.model} done"
    return f"{suite} COMPLETE ({runner.llm.model})"


def write_report(evals: Path, store: Store) -> str:
    cases = parse_jsonl(ClassificationCase, (evals / "classification.jsonl").read_text())
    results = store.results("classification")
    reported, dev = eval_retrieval.load(evals, "retrieval"), eval_retrieval.load(evals, "retrieval_dev")
    retrieval, tuning = store.results("retrieval"), store.results("retrieval_dev")
    citation = store.results("citation")
    documents = store.results("documents")
    days = sorted({r.at.date().isoformat() for r in [*results, *retrieval, *citation, *documents]})
    text = render(
        [
            render_classification(cases, results),
            render_retrieval(reported, dev, retrieval, tuning),
            render_citation(reported, citation),
            render_documents(
                eval_documents.groups(evals),
                {name: expected["doc_type"] for name, (_, expected) in eval_documents.load(evals).items()},
                documents,
            )
            if (evals / "documents").exists()
            else "",
        ],
        run_dates=" to ".join(dict.fromkeys([days[0], days[-1]])) if days else "not yet",
    )
    (evals / "report.md").write_text(text)
    return text


def _commit() -> str:
    try:
        command = ["git", "-C", str(EVALS_DIR), "rev-parse", "--short", "HEAD"]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _backends(settings: Settings) -> list[LLMProvider]:
    try:
        configured = make_llm(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None
    return [KeywordLLM()] if configured.is_baseline else [KeywordLLM(), configured]


def tuned_threshold(store: Store, evals: Path, embedder: Embedder) -> float:
    dev = eval_retrieval.load(evals, "retrieval_dev")
    found = {
        r.case_id: r.output["found"] for r in store.results("retrieval_dev") if r.backend == embedder.model
    }
    if set(found) != {c.id for c in dev}:
        raise StopRun("run the retrieval suite first: it chooses the similarity threshold")
    return choose_threshold(dev, found)


def _embedders(settings: Settings) -> list[Embedder]:
    try:
        configured = make_embedder(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None
    return [HashingEmbedder()] if configured.is_baseline else [HashingEmbedder(), configured]


def _run_documents(settings: Settings, runner: Runner) -> None:
    backends = [(TesseractBackend(psm=settings.tesseract_psm), False)]
    if not settings.ollama_vision_model:
        print("documents: no vision model (OLLAMA_VISION_MODEL is not set)")
    elif runner.sessions is None:
        print("documents: vision model skipped: DATABASE_URL is not set (model calls are audited)")
    else:
        backends.append((make_vision_backend(replace(settings, llm_provider="ollama")), True))
    for backend, is_model in backends:
        print(f"documents: {backend.name}")
        if why := eval_documents.run_documents(runner, backend, EVALS_DIR, is_model=is_model):
            print(f"documents: {backend.name} skipped: {why}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--suite", choices=(*SUITES, "all"), default="all")
    parser.add_argument("--token-budget", type=int, default=DAILY_BUDGET, help="tokens in any 24 hours")
    parser.add_argument(
        "--min-interval", type=float, default=MIN_INTERVAL_S, help="seconds between real-model calls"
    )
    parser.add_argument("--max-requests", type=int, default=MAX_REQUESTS, help="real-model calls in this run")
    parser.add_argument("--report-only", action="store_true", help="render saved results, run nothing")
    args = parser.parse_args(argv)

    store = Store(EVALS_DIR / "results")
    if args.report_only:
        print(write_report(EVALS_DIR, store))
        return
    settings = Settings.from_env(dict(os.environ))
    wanted = SUITES if args.suite == "all" else (args.suite,)
    # The LLM settings are only read for the suites that use a text model.
    backends = _backends(settings) if {"classification", "citation"} & set(wanted) else []
    if len(backends) > 1 and not settings.database_url:
        raise SystemExit("error: a real model needs DATABASE_URL, because every call is audited")
    engine = make_engine(settings.database_url) if settings.database_url else None
    cases = parse_jsonl(ClassificationCase, (EVALS_DIR / "classification.jsonl").read_text())
    sessions = make_sessionmaker(engine) if engine else None
    postgres = engine is not None and engine.dialect.name == "postgresql"
    if not postgres and {"retrieval", "citation"} & set(wanted):
        print("retrieval and citation skipped: they need DATABASE_URL to name a Postgres database")
    embedders = _embedders(settings) if postgres and {"retrieval", "citation"} & set(wanted) else []

    pacer = Pacer(args.min_interval, max_requests=args.max_requests)

    def runner(llm: LLMProvider) -> Runner:
        return Runner(llm, settings, store, sessions, budget=args.token_budget, pacer=pacer)

    stopped = None
    ran: dict[str, Runner] = {}  # suite -> the runner of its last, so the real, model
    try:
        if "classification" in wanted:
            for llm in backends:
                print(f"classification: {llm.model}")
                ran["classification"] = runner(llm)
                run_classification(ran["classification"], cases)
        if "retrieval" in wanted:
            for embedder in embedders:
                print(f"retrieval: {embedder.model}")
                eval_retrieval.run_retrieval(runner(KeywordLLM()), embedder, EVALS_DIR)
        if "citation" in wanted and embedders:
            # The configured embedding model if there is one, else the baseline.
            embedder = embedders[-1]
            threshold = tuned_threshold(store, EVALS_DIR, embedder)
            for llm in backends:
                print(f"citation: {llm.model} with {embedder.model}")
                ran["citation"] = runner(llm)
                eval_retrieval.run_citation(ran["citation"], embedder, EVALS_DIR, threshold=threshold)
        if "documents" in wanted:
            _run_documents(settings, runner(KeywordLLM()))
    except StopRun as exc:
        stopped = str(exc)
    finally:
        if engine:
            engine.dispose()
    write_report(EVALS_DIR, store)
    print(f"report written to {EVALS_DIR / 'report.md'}")
    if stopped:
        print(f"stopped: {stopped}. Run again to continue.")
    if ran:
        print(f"model requests in this run: {pacer.requests}")
    for suite, last in ran.items():
        print(outcome(suite, last))
    # Reaching --max-requests is how a run is meant to end; anything else is a failure to a script.
    if stopped and not stopped.startswith("--max-requests"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
