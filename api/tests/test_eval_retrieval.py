from app.domain.eval_cases import RetrievalCase
from app.domain.eval_report import (
    THRESHOLDS,
    best_thresholds,
    choose_threshold,
    mode_key,
    retrieval_metrics,
)


def case(case_id, kind="paraphrase", gold=("a",)):
    return RetrievalCase(id=case_id, subject="s", body="b", kind=kind, gold=gold)


CASES = (case("one"), case("two", "two-passages", ("a", "b")), case("none", "unanswerable", ()))


def test_metrics():
    found = {"one": ["x", "a"], "two": ["a", "x", "y"], "none": []}
    assert retrieval_metrics(CASES, found) == {
        "hit@1": "1/2 (50%)",
        "hit@3": "2/2 (100%)",
        "MRR": "0.75",
        "recall@3, two passages": "1/2 (50%)",
        "no answer, nothing returned": "1/1 (100%)",
    }


def found_by(threshold_to_lists):
    return {c.id: {mode_key("vector", t): threshold_to_lists(t)[c.id] for t in THRESHOLDS} for c in CASES}


def test_threshold_prefers_hits_then_abstention_then_the_lowest():
    def lists(t):
        return {
            "one": ["a"] if t <= 0.6 else [],
            "two": ["a", "b"] if t <= 0.6 else [],
            "none": ["x"] if t < 0.3 else [],
        }

    assert choose_threshold(CASES, found_by(lists)) == 0.3
    assert best_thresholds(CASES, found_by(lists)) == [0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6]
