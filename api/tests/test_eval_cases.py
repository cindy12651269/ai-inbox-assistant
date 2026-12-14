import json
from collections import Counter
from pathlib import Path

import pytest

from app.cli.make_eval_documents import SPECS
from app.domain.eval_cases import (
    ClassificationCase,
    KbPassage,
    RetrievalCase,
    parse_jsonl,
    unknown_gold,
)
from app.domain.kb import check_source, prepare_chunks, prepare_query
from app.fixtures import gold

EVALS = Path(__file__).resolve().parents[2] / "evals"


def load(name, model):
    return parse_jsonl(model, (EVALS / f"{name}.jsonl").read_text())


def test_classification_set_has_five_per_category():
    cases = load("classification", ClassificationCase)
    assert len(cases) == 25
    assert set(Counter(c.category for c in cases).values()) == {5}


@pytest.mark.parametrize(("name", "size"), [("retrieval", 20), ("retrieval_dev", 12)])
def test_retrieval_sets_point_at_existing_passages(name, size):
    cases = load(name, RetrievalCase)
    assert len(cases) == size
    assert not unknown_gold(cases, load("kb", KbPassage))


def test_dev_and_reported_retrieval_cases_share_nothing():
    reported, dev = load("retrieval", RetrievalCase), load("retrieval_dev", RetrievalCase)
    for key in (lambda c: c.id, lambda c: c.subject, lambda c: c.body):
        assert not {key(c) for c in reported} & {key(c) for c in dev}
    # No passage is both tuned on and reported.
    assert not {g for c in reported for g in c.gold} & {g for c in dev for g in c.gold}


def test_each_passage_is_ingested_as_one_unchanged_chunk():
    passages = load("kb", KbPassage)
    assert len(passages) >= 60
    for p in passages:
        check_source(f"{p.id}.md")
        assert prepare_chunks(p.text.encode()) == [p.text], p.id


def test_queries_are_not_cut_or_masked():
    for name in ("retrieval", "retrieval_dev"):
        for c in load(name, RetrievalCase):
            query = f"{c.subject}\n{c.body}"
            assert prepare_query(query) == query, c.id


def test_wrong_gold_count_is_refused():
    with pytest.raises(ValueError, match="needs 0"):
        parse_jsonl(RetrievalCase, '{"id":"a","subject":"s","body":"b","kind":"unanswerable","gold":["x"]}')


def test_repeated_id_is_refused():
    line = '{"id":"a","text":"t"}'
    with pytest.raises(ValueError, match="unique"):
        parse_jsonl(KbPassage, f"{line}\n{line}")


def test_the_document_set_has_fifteen_cases_with_gold():
    extra = json.loads((EVALS / "documents" / "gold.json").read_text())
    assert not extra.keys() & gold().keys()
    assert len(extra) + len(gold()) == 15
    assert extra == {s.filename: {"doc_type": s.doc_type, "fields": s.fields} for s in SPECS}
    assert all((EVALS / "documents" / name).read_bytes().startswith(b"%PDF") for name in extra)
