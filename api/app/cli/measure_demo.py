"""Measure what one demo email costs in model tokens, to size the demo's limits (ADR 0015).

Runs the triage flow on synthetic emails with the three longest demo passages. No database, and
nothing is stored. Prints token counts only. Needs a real `LLM_PROVIDER` in the environment.

Usage: python -m app.cli.measure_demo [--pause SECONDS]
"""

from __future__ import annotations

import argparse
import statistics
import time
import uuid

from app.config import Settings
from app.domain.kb import prepare_chunks
from app.fixtures import KB_DIR
from app.flow.graph import build_graph
from app.flow.state import AuditBuffer, FlowDeps, MessageView
from app.llm.base import LLMConfigError, LLMProvider, LLMRateLimited
from app.llm.factory import make_llm
from app.mail.fixtures import SEED_EMAILS
from app.retrieval.base import OnModelCall, Passage
from app.retrieval.stub import EmptyContactMemory

MAX_BODY_CHARS = 2000  # the demo's input limit


class LongestPassages:
    """The three longest passages of the demo knowledge base: the most a draft prompt can hold."""

    def __init__(self) -> None:
        chunks = [(p.name, c) for p in sorted(KB_DIR.glob("*.md")) for c in prepare_chunks(p.read_bytes())]
        longest = sorted(chunks, key=lambda item: -len(item[1]))[:3]
        self.passages = [Passage(f"passage-{i}", name, text) for i, (name, text) in enumerate(longest)]

    def search(self, org_id: str, query: str, k: int, *, on_call: OnModelCall) -> list[Passage]:
        return self.passages[:k]


def samples() -> list[tuple[str, str]]:
    """Three ordinary synthetic emails, and one as long as the demo accepts."""
    ordinary = [SEED_EMAILS[i].message for i in (0, len(SEED_EMAILS) // 2, len(SEED_EMAILS) - 1)]
    longest = " ".join(s.message.body for s in SEED_EMAILS)[:MAX_BODY_CHARS]
    return [(m.subject, m.body) for m in ordinary] + [("A long message", longest)]


def measure(
    llm: LLMProvider, settings: Settings, subject: str, body: str
) -> tuple[list[tuple[str, int, int]], bool]:
    """(step, input tokens, output tokens) of each LLM call, and whether the run got a draft."""
    deps = FlowDeps(
        llm=llm,
        kb=LongestPassages(),
        memory=EmptyContactMemory(),
        max_output_tokens=settings.llm_max_output_tokens,
    )
    audit = AuditBuffer()
    view = MessageView(uuid.uuid4(), "measure", "visitor@example.com", subject, body)
    state = build_graph(deps, audit).invoke({"message": view})
    calls = [
        (e["refs"]["step"], e["refs"].get("input_tokens"), e["refs"].get("output_tokens"))
        for e in audit.entries
        if e["action"] == "llm.call"
    ]
    return calls, "draft" in state


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pause", type=float, default=30.0, help="seconds between emails, for the rate limit"
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    try:
        llm = make_llm(settings)
    except LLMConfigError as exc:
        raise SystemExit(f"error: {exc}") from None
    if llm.is_baseline:
        raise SystemExit("error: set LLM_PROVIDER to a real model; the baseline uses no tokens")

    totals = []
    print(f"model={llm.model} max_output_tokens={settings.llm_max_output_tokens}")
    for number, (subject, body) in enumerate(samples(), 1):
        if number > 1:
            time.sleep(args.pause)
        try:
            calls, drafted = measure(llm, settings, subject, body)
        except LLMRateLimited:
            raise SystemExit("error: rate limited; run again with a longer --pause") from None
        if any(i is None or o is None for _, i, o in calls):
            raise SystemExit("error: the provider did not report usage")
        total = sum(i + o for _, i, o in calls)
        totals.append(total)
        steps = " ".join(f"{step}={i}+{o}" for step, i, o in calls)
        print(f"email={number} body_chars={len(body)} {steps} total={total} drafted={drafted}")
    print(f"emails={len(totals)} median={statistics.median(totals):.0f} max={max(totals)}")


if __name__ == "__main__":
    main()
