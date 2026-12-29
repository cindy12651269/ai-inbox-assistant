"""Default flow dependencies: the models chosen by the environment, and the knowledge base.

With no `LLM_PROVIDER` and no model setting, the LLM is the offline keyword baseline; with no
`EMBEDDING_PROVIDER`, embeddings are the word-hashing baseline. Contact memory is read from the
database (task 1.8); without sessions (tests) there is none.
"""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.flow.state import FlowDeps, claim_lease_for
from app.llm.embeddings import make_embedder
from app.llm.factory import make_llm
from app.notify.factory import make_notifier
from app.retrieval.base import KnowledgeBase
from app.retrieval.memory import PgContactMemory
from app.retrieval.postgres import PgKnowledgeBase
from app.retrieval.stub import EmptyContactMemory
from app.services.triage_steps import StepStore


def default_deps(
    settings: Settings | None = None,
    *,
    sessions: sessionmaker[Session] | None = None,
    kb: KnowledgeBase | None = None,
) -> FlowDeps:
    """`sessions` builds the Postgres knowledge base. Tests pass their own `kb` instead; there is
    no silent stand-in when neither is given."""
    settings = settings or Settings.from_env()
    if kb is None:
        if sessions is None:
            raise ValueError("default_deps needs database sessions or a knowledge base")
        kb = PgKnowledgeBase(sessions, make_embedder(settings))
    return FlowDeps(
        llm=make_llm(settings),
        kb=kb,
        memory=PgContactMemory(sessions) if sessions is not None else EmptyContactMemory(),
        claim_lease=claim_lease_for(settings.llm_timeout_s),
        max_output_tokens=settings.llm_max_output_tokens,
        notifier=make_notifier(settings),
        notice_link_base=settings.app_base_url,
        # Not in the public demo, which never runs a message twice (ADR 0030).
        steps=StepStore(sessions) if sessions is not None and not settings.demo_mode else None,
    )
