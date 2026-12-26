"""Bounded masking (ADR 0007): free text is cut before `pii.mask`, so its worst case stays fast,
and the cut never leaves a fragment of personal data too short to be masked."""

from __future__ import annotations

import pytest

from app.db.audit import record
from app.db.models import AuditLog
from app.db.org import bind_org
from app.domain.guardrail import MAX_BODY_CHARS, check_draft
from app.domain.ids import MAX_REF_LEN, is_safe_ref
from app.domain.pii import LOG_TEXT_MAX, mask, mask_for_log, truncate_for_log
from app.domain.triage import Category
from tests.timing import fastest

# Each worst case for the masker's regexes: the email pattern rescans word/dot runs from every
# boundary; the phone pattern rescans digit/separator runs.
WORST = {
    "word_dot_run": "a." * 50_000,
    "word_dash_run": "a-" * 50_000,
    "digit_separator_run": "1-" * 50_000,
    "digit_space_run": "1 " * 50_000,
    "domain_run": "a@" + "a." * 50_000,
    "mixed": ("x.y@" + "1 " * 10) * 5_000,
}
BUDGET_S = 0.2


@pytest.mark.parametrize("name", WORST)
def test_mask_for_log_is_fast_on_worst_case_input(name):
    assert fastest(lambda: mask_for_log(WORST[name]), BUDGET_S) < BUDGET_S


@pytest.mark.parametrize("name", WORST)
def test_guardrail_is_fast_at_its_cap(name):
    body = WORST[name][:MAX_BODY_CHARS]
    assert fastest(lambda: check_draft(body, [], [], category=Category.OTHER), BUDGET_S) < BUDGET_S


def test_guardrail_refuses_bodies_over_the_cap():
    with pytest.raises(ValueError):
        check_draft("x" * (MAX_BODY_CHARS + 1), [], [], category=Category.OTHER)


@pytest.fixture
def session(session):
    bind_org(session, "acme")  # every audit row needs an org
    return session


@pytest.mark.parametrize("name", WORST)
def test_audit_record_is_fast_and_bounded(session, name):
    def run():
        record(session, actor=WORST[name], action="t", entity="e", payload={"text": WORST[name]})

    # Each run starts from nothing, so that one row is left however many runs there were.
    assert fastest(run, BUDGET_S, before=session.rollback) < BUDGET_S
    session.flush()
    row = session.query(AuditLog).one()
    assert len(row.payload["text"]) <= LOG_TEXT_MAX + 32
    assert len(row.actor) <= 255


def test_is_safe_ref_refuses_long_strings_before_masking():
    assert not is_safe_ref("a" * (MAX_REF_LEN + 1))
    assert fastest(lambda: is_safe_ref("a." * 50_000), BUDGET_S) < BUDGET_S


def test_short_text_is_unchanged():
    assert truncate_for_log("hello", 10) == "hello"


@pytest.mark.parametrize(
    "text",
    [
        "please call 415 555 0134 tomorrow",
        "please call 415-555-0134 tomorrow",
        "please call +1 (415) 555-0134 tomorrow",
        "write to maria.lopez@example.com tomorrow",
        "id A123456789 on file",
    ],
)
def test_cut_never_leaves_an_unmasked_fragment(text):
    for limit in range(1, len(text)):
        out = mask_for_log(text, limit)
        digits = sum(c.isdigit() for c in out.split("…")[0])
        assert digits < 3 or "*" in out, (limit, out)
        assert "lopez" not in out and "maria.lopez" not in out or "***@" in out, (limit, out)


def test_cut_keeps_a_marker_with_the_dropped_length():
    text = "word " * 1000
    out = truncate_for_log(text, 100)
    assert out.endswith("chars]") and len(out) < 130


def test_audit_payload_is_cut_then_masked(session):
    long = "x " * 2000 + "call 415-555-0134"
    record(session, actor="t", action="t", entity="e", payload={"a": "415-555-0134 " + long})
    session.flush()
    stored = session.query(AuditLog).one().payload["a"]
    assert "415-555-0134" not in stored and stored.startswith("********34 ")


def test_mask_unchanged_for_normal_text():
    assert mask("contact jane.doe@example.com today") == "contact j***@example.com today"
