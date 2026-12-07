"""Default flow dependencies: the LLM chosen by `LLM_PROVIDER`, and retrieval stubs.

With no `LLM_PROVIDER` and no model setting, the LLM is the offline keyword baseline. The real KB and contact
memory come with tasks 1.7 and 1.8.
"""

from __future__ import annotations

from app.config import Settings
from app.flow.state import FlowDeps, claim_lease_for
from app.llm.factory import make_llm
from app.retrieval.stub import EmptyContactMemory, StaticKnowledgeBase


def default_deps(settings: Settings | None = None) -> FlowDeps:
    settings = settings or Settings.from_env()
    return FlowDeps(
        llm=make_llm(settings),
        kb=StaticKnowledgeBase(),
        memory=EmptyContactMemory(),
        claim_lease=claim_lease_for(settings.llm_timeout_s),
    )
