"""Retrieval without a database: query preparation, fusion, wiring and the audit of the query call."""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from app.domain.kb import MAX_QUERY_CHARS, MAX_SEARCH_TERMS, RRF_K, fuse, prepare_query, search_terms
from app.fixtures import KB_DIR
from app.flow.defaults import default_deps
from app.flow.state import FlowDeps
from app.llm.embeddings import HashingEmbedder
from app.retrieval.base import ModelCall
from app.retrieval.postgres import PgKnowledgeBase
from app.retrieval.stub import EmptyContactMemory
from app.services import kb
from app.services.triage import triage_message
from tests.factories import audit_rows
from tests.stubs import StaticKnowledgeBase
from tests.test_triage_flow import ScriptedLLM, _add_message


def test_a_query_is_bounded_and_masked():
    query = prepare_query("Call 415\u200b555\x000134 or write to jane@example.com\n" + "word " * 800)
    assert "jane@" not in query and "j***@example.com" in query
    assert len(query) <= MAX_QUERY_CHARS and "chars]" not in query
    assert "555" not in prepare_query("Call 415\u200b555\u200b0134")


@pytest.mark.parametrize(
    "tail",
    [
        "415 555 0134",
        "Tel:\n415 555 0134",
        "Tel:\t(415)555 0134",
        "Tel:415 555 0134",
        "Tel:\n(415)555 0134",
        "Tel:415\u2013555 0134",
        "Tel:\uff14\uff11\uff15 \uff15\uff15\uff15 \uff10\uff11\uff13\uff14",
    ],
)
@pytest.mark.parametrize("offset", range(4, 20))
def test_a_cut_query_never_ends_in_part_of_a_number(tail, offset):
    query = prepare_query("a " * ((MAX_QUERY_CHARS - offset) // 2) + tail + " and more" * 3)
    assert "415" not in query and "\uff14\uff11\uff15" not in query


def test_search_terms_are_distinct_words_without_masked_tokens():
    terms = search_terms("Damaged DAMAGED order! j***@example.com *******34 it's 5 o'clock & | !( )")
    assert terms == ["damaged", "order", "s", "5", "o", "clock"]  # "it" is a stopword
    assert len(search_terms(" ".join(f"w{i}" for i in range(500)))) == MAX_SEARCH_TERMS


def test_fusion_favours_what_both_methods_rank():
    assert fuse(["a", "b"], ["b", "c"]) == ["b", "a", "c"]
    assert fuse(["a"], ["b"]) == ["a", "b"]  # a tie keeps first appearance
    assert fuse([], []) == [] and RRF_K == 60


def test_default_deps_never_falls_back_to_a_stand_in():
    with pytest.raises(ValueError):
        default_deps()


class CallingKB(StaticKnowledgeBase):
    def __init__(self, call, fail=None):
        super().__init__()
        self.call, self.fail = call, fail

    def search(self, org_id, query, k, *, on_call):
        on_call(self.call)
        if self.fail:
            raise self.fail
        return super().search(org_id, query, k, on_call=on_call)


def _run(session, knowledge_base):
    message = _add_message(session)
    deps = FlowDeps(llm=ScriptedLLM(), kb=knowledge_base, memory=EmptyContactMemory())
    return message, triage_message(session, message.id, deps)


def test_the_query_embedding_is_audited_with_the_run(session):
    message, _ = _run(session, CallingKB(ModelCall("m", 12, tokens=8, cost_usd=Decimal("0"))))
    [row] = audit_rows(session, "embedding.call")
    assert (row.model, row.tokens, row.latency_ms, row.entity) == ("m", 8, 12, f"message:{message.id}")
    assert row.payload == {
        "org_id": "acme",
        "message_id": str(message.id),
        "purpose": "query",
        "inputs": 1,
        "valid": True,
    }


def test_a_failed_query_embedding_is_audited_although_the_run_fails(session):
    call = ModelCall("m", 3, error="TimeoutError")
    with pytest.raises(TimeoutError):
        _run(session, CallingKB(call, fail=TimeoutError()))
    [row] = audit_rows(session, "embedding.call")
    assert row.payload["valid"] is False and row.payload["error"] == "TimeoutError"
    assert [r.action for r in audit_rows(session)].count("triage.failed") == 1


def test_the_demo_knowledge_base_files_can_be_ingested(session):
    from app.cli.seed_demo import seed_knowledge_base

    files = list(KB_DIR.glob("*.md"))
    assert len(files) == 5
    assert seed_knowledge_base(session, HashingEmbedder(), "demo") == 5
    before = len(audit_rows(session))
    assert seed_knowledge_base(session, HashingEmbedder(), "demo") == 5
    assert len(audit_rows(session)) == before  # unchanged: no call, no write
    assert kb.delete_document(session, org_id="demo", source=files[0].name) == 1


def test_an_empty_query_makes_no_call_and_needs_no_database():
    calls = []
    empty = PgKnowledgeBase(None, HashingEmbedder())
    assert empty.search("acme", "  \n ", 3, on_call=calls.append) == [] and calls == []


def test_markdown_emphasis_is_not_mistaken_for_masking():
    assert search_terms("a *refund* for the **damaged** one") == [
        "refund",
        "damaged",
        "one",
    ]


@pytest.mark.parametrize("filler", ["-", "1", "1-", "( "])
def test_a_crafted_email_does_not_stall_query_preparation(filler):
    started = time.monotonic()
    prepare_query(filler * (1900 // len(filler)) + "!" + "a" * 200)
    assert time.monotonic() - started < 1.0


def test_the_baseline_reply_does_not_show_the_passage_id():
    from app.llm.keyword import draft

    reply = draft(
        "## Email\nSubject: x\n\ny\n## Knowledge base\n[3f9a1c2e-4155-4550-9134-000000000000] (a) b\n"
    )
    assert reply["cited_passage_ids"] and "3f9a1c2e" not in reply["body"]


@pytest.mark.parametrize("length", range(MAX_QUERY_CHARS - 24, MAX_QUERY_CHARS + 2))
def test_a_cut_never_splits_an_address_in_text_without_spaces(length):
    query = prepare_query("\u6f22" * length + "\uff0cjane.doe@example.com\u3002" + "\u6f22" * 50)
    assert "jane.doe" not in query and len(query) <= MAX_QUERY_CHARS


def test_a_long_email_is_cut_to_the_limit_or_just_under_it():
    assert len(prepare_query("word " * 3000)) == MAX_QUERY_CHARS


def test_stopwords_do_not_use_up_the_search_terms():
    email = (
        " ".join(["the and of to a in is it"] * 30) + " " + " ".join(f"w{i}" for i in range(MAX_SEARCH_TERMS))
    )
    terms = search_terms(email)
    assert len(terms) == MAX_SEARCH_TERMS and terms[0] == "w0" and terms[-1] == f"w{MAX_SEARCH_TERMS - 1}"
    assert search_terms("The and of") == []
