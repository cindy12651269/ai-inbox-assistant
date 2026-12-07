"""Default flow dependencies: offline keyword baseline and retrieval stubs.

Real LLM providers come with the eval (1.10) and the provider switch (2.12); the real KB and
contact memory with tasks 1.7 and 1.8.
"""

from __future__ import annotations

from app.flow.state import FlowDeps
from app.llm.keyword import KeywordLLM
from app.retrieval.stub import EmptyContactMemory, StaticKnowledgeBase


def default_deps() -> FlowDeps:
    return FlowDeps(llm=KeywordLLM(), kb=StaticKnowledgeBase(), memory=EmptyContactMemory())
