"""Review of extractions: pure rules, the service, and the approve/reject race."""

from __future__ import annotations

import json
import threading

import pytest
from sqlalchemy import select

from app.db.base import Base
from app.db.models import DraftRecord, Extraction, MessageAttachment
from app.domain.extraction import FIELD_NAMES, DocType, ExtractedField, ExtractionStatus, Issue
from app.domain.extraction_review import (
    InvalidCorrection,
    ReviewAction,
    ReviewNotAllowed,
    apply_corrections,
    review_target,
)
from app.services import extraction_review as service
from app.services.review import Conflict, InvalidInput, NotFound
from tests.conftest import _sqlite_engine, new_session
from tests.factories import (
    FIELD_VALUES,
    NOW,
    ORG,
    OTHER_ORG,
    OTHER_REVIEWER,
    REVIEWER,
    add_draft,
    add_extraction,
    audit_rows,
)

# --- pure rules ---------------------------------------------------------------------------------

# The actions on a queued extraction. Reopen starts elsewhere and is tested on its own.
TARGET = {"approve": "approved", "correct": "corrected", "reject": "rejected"}


ALLOWED = {("needs_review", action): target for action, target in TARGET.items()}
ALLOWED["validated", "reopen"] = "needs_review"


@pytest.mark.parametrize("action", list(ReviewAction))
@pytest.mark.parametrize("status", list(ExtractionStatus))
def test_each_action_starts_from_one_status(status, action):
    if (status, action) in ALLOWED:
        assert review_target(status, action, REVIEWER) == ALLOWED[status, action]
    else:
        with pytest.raises(ReviewNotAllowed):
            review_target(status, action, REVIEWER)


@pytest.mark.parametrize("actor", ["", "reviewer:", "system:extraction", "ana"])
@pytest.mark.parametrize("action", list(ReviewAction))
def test_only_a_reviewer_may_act(action, actor):
    source = next(s for s, a in ALLOWED if a == action)
    with pytest.raises(ReviewNotAllowed):
        review_target(ExtractionStatus(source), action, actor)


FIELDS = [ExtractedField(k, v, 0.9, 1) for k, v in FIELD_VALUES.items()]


def fix(doc_type=DocType.INVOICE, *, new_doc_type=None, certain=True, **corrections):
    return apply_corrections(
        doc_type, FIELDS, corrections, new_doc_type=new_doc_type, doc_type_certain=certain
    )


def test_corrected_field_is_certain_and_has_no_page():
    result = fix(total="1250.00", vendor="Acme Supplies")  # the vendor is unchanged, so ignored
    by_name = {f.name: f for f in result.fields}
    assert result.changed == ("total",) and result.issues == ()
    assert by_name["total"] == ExtractedField("total", "1250.00", 1.0, None)
    assert by_name["vendor"] == FIELDS[0]
    assert [f.name for f in result.fields] == list(FIELD_NAMES)


def test_values_are_tidied():
    by_name = {f.name: f.value for f in fix(vendor="  Beta \n Ltd ", currency="eur").fields}
    assert (by_name["vendor"], by_name["currency"]) == ("Beta Ltd", "EUR")


@pytest.mark.parametrize(
    ("corrections", "issue"),
    [
        ({"total": "2.315,50"}, ("total", "not_plain_amount")),  # `validate` alone reads 2.3155
        ({"total": "1,240.00"}, ("total", "not_plain_amount")),
        ({"total": "1e5"}, ("total", "not_plain_amount")),
        ({"total": "٣٤"}, ("total", "not_plain_amount")),
        ({"total": "NaN"}, ("total", "not_a_number")),
        ({"total": "0.00"}, ("total", "not_positive")),
        ({"total": "-5.00"}, ("total", "not_positive")),
        ({"total": None}, ("total", "missing")),
        ({"vendor": "   "}, ("vendor", "missing")),
        ({"issue_date": "09/11/2026"}, ("issue_date", "not_iso_date")),
        ({"due_date": "2026-02-30"}, ("due_date", "not_iso_date")),
        ({"due_date": "2026-11-08"}, ("due_date", "before_issue_date")),
        ({"currency": "XYZ"}, ("currency", "unknown_currency")),
    ],
)
def test_corrected_values_are_validated_again(corrections, issue):
    found = Issue(*issue)
    assert found in fix(**corrections).issues and found.blocking


@pytest.mark.parametrize("value", ["a\x00b", "a‮b", "x" * 201])
def test_unusable_text_is_refused_without_quoting_it(value):
    with pytest.raises(InvalidCorrection) as exc:
        fix(vendor=value)
    assert value not in str(exc.value)


def test_unchanged_ocr_text_is_never_refused():
    """A form that sends every field must not fail on a soft hyphen the reviewer never typed."""
    odd = [ExtractedField("vendor", "Acme\u00adSupplies", 0.9, 1), *FIELDS[1:]]
    result = apply_corrections(DocType.INVOICE, odd, {"vendor": "Acme\u00adSupplies", "total": "1250.00"})
    assert result.changed == ("total",) and result.fields[0] == odd[0]


def test_unknown_field_and_empty_correction_are_refused():
    with pytest.raises(InvalidCorrection):
        fix(iban="1")
    with pytest.raises(InvalidCorrection):
        fix()


def test_doc_type_correction_settles_the_type():
    assert Issue("doc_type", "unknown") in fix(DocType.UNKNOWN, vendor="B").issues
    result = fix(DocType.UNKNOWN, new_doc_type=DocType.QUOTE, certain=False)
    assert (result.doc_type, result.changed, result.issues) == (DocType.QUOTE, ("doc_type",), ())


# --- service ------------------------------------------------------------------------------------


def act(session, x, action, *, org=ORG, reviewer=REVIEWER, version=1, **kwargs):
    defaults = {
        "approve": {},
        "correct": {"fields": {"total": "1250.00"}, "doc_type": None},
        "reject": {"reason": "not an invoice"},
        "reopen": {},
    }[action]
    return getattr(service, action)(
        session,
        org_id=org,
        extraction_id=x.id,
        reviewer=reviewer,
        expected_version=version,
        now=NOW,
        **{**defaults, **kwargs},
    )


def fresh(session, x) -> Extraction:
    session.expire_all()
    return session.get(Extraction, x.id)


@pytest.mark.parametrize("action", TARGET)
def test_allowed_transition_bumps_the_version_and_audits(session, action):
    x = add_extraction(session)
    result = act(session, x, action)
    row = result.extraction
    assert result.changed and (row.status, row.version) == (TARGET[action], 2)
    assert row.reviewed_by == REVIEWER and row.reviewed_at is not None
    [audit] = audit_rows(session)
    assert (audit.action, audit.actor, audit.entity) == (
        f"extraction.{action}",
        REVIEWER,
        f"extraction:{x.id}",
    )
    assert audit.payload["from_status"] == "needs_review"
    assert audit.payload["to_status"] == TARGET[action] and audit.payload["version"] == 2


@pytest.mark.parametrize(
    ("status", "action"),
    [
        (status, action)
        for status in ("validated", "approved", "corrected", "rejected")
        for action in TARGET
        # approve on approved and reject on rejected are repeats, tested below
        if (status, action) not in {("approved", "approve"), ("rejected", "reject")}
    ],
)
def test_forbidden_transition_changes_nothing(session, status, action):
    x = add_extraction(session, status=status)
    with pytest.raises(Conflict):
        act(session, x, action)
    row = fresh(session, x)
    assert (row.status, row.version, row.reviewed_by) == (status, 1, None)
    assert row.fields == row.original_fields and audit_rows(session) == []


@pytest.mark.parametrize("action", TARGET)
def test_repeat_is_a_no_op_even_with_a_stale_version(session, action):
    x = add_extraction(session)
    act(session, x, action)
    again = act(session, x, action, reviewer=OTHER_REVIEWER)
    assert not again.changed and again.extraction.version == 2
    assert again.extraction.reviewed_by == REVIEWER and len(audit_rows(session)) == 1


@pytest.mark.parametrize(
    "other",
    [
        {"fields": {"total": "1260.00"}},
        {"fields": {"total": "1250.00", "vendor": "Beta"}},
        {"fields": {"vendor": "Beta"}},
        {"fields": {"total": "a\x00"}},
        {"doc_type": DocType.QUOTE},
    ],
)
def test_a_different_second_correction_conflicts(session, other):
    x = add_extraction(session)
    act(session, x, "correct")
    with pytest.raises(Conflict):
        act(session, x, "correct", version=2, **other)
    assert fresh(session, x).version == 2 and len(audit_rows(session)) == 1


@pytest.mark.parametrize("action", TARGET)
def test_stale_version_conflicts(session, action):
    x = add_extraction(session, issues=[("total", "missing")])  # a conflict wins over blocking issues
    with pytest.raises(Conflict):
        act(session, x, action, version=7)
    assert fresh(session, x).status == "needs_review"


@pytest.mark.parametrize("action", TARGET)
def test_other_org_is_not_found(session, action):
    x = add_extraction(session)
    with pytest.raises(NotFound):
        act(session, x, action, org=OTHER_ORG)
    assert fresh(session, x).version == 1 and audit_rows(session) == []


@pytest.mark.parametrize("issue", [("total", "low_confidence"), ("due_date", "not_found")])
def test_approve_accepts_non_blocking_issues_and_keeps_them(session, issue):
    x = add_extraction(session, issues=[issue])
    row = act(session, x, "approve").extraction
    assert row.status == "approved" and row.issues == [{"field": issue[0], "problem": issue[1]}]
    assert audit_rows(session)[0].payload["issues"] == [":".join(issue)]


@pytest.mark.parametrize(
    "issue",
    [
        ("total", "missing"),
        ("total", "not_a_number"),
        ("due_date", "before_issue_date"),
        ("currency", "unknown_currency"),
        ("doc_type", "unknown"),
        ("document", "encrypted"),
        ("total", "a_code_added_later"),
    ],
)
def test_approve_refuses_blocking_issues(session, issue):
    x = add_extraction(session, issues=[issue, ("vendor", "low_confidence")])
    with pytest.raises(service.BlockingIssues) as exc:
        act(session, x, "approve")
    assert exc.value.issues == [Issue(*issue)]
    assert fresh(session, x).status == "needs_review" and audit_rows(session) == []


def test_correct_must_clear_every_blocking_issue(session):
    x = add_extraction(
        session,
        values={"total": None, "currency": None},
        issues=[("total", "missing"), ("currency", "missing")],
    )
    with pytest.raises(service.BlockingIssues) as exc:
        act(session, x, "correct")  # the total only
    assert exc.value.issues == [Issue("currency", "missing")]
    assert fresh(session, x).fields == x.original_fields

    row = act(session, x, "correct", fields={"total": "1250.00", "currency": "USD"}).extraction
    assert row.status == "corrected" and row.issues == []
    assert {f["name"]: f["value"] for f in row.original_fields}["total"] is None


def test_correct_keeps_non_blocking_issues_of_other_fields(session):
    x = add_extraction(session, values={"due_date": None}, issues=[("doc_type", "low_confidence")])
    row = act(session, x, "correct").extraction
    assert {(i["field"], i["problem"]) for i in row.issues} == {
        ("doc_type", "low_confidence"),
        ("due_date", "not_found"),
    }


def test_unreadable_document_can_be_typed_in(session):
    x = add_extraction(
        session,
        doc_type="unknown",
        values=dict.fromkeys(FIELD_VALUES),
        issues=[("document", "timeout")],
    )
    with pytest.raises(service.BlockingIssues):
        act(session, x, "correct")
    result = act(session, x, "correct", fields=FIELD_VALUES, doc_type=DocType.INVOICE)
    assert (result.extraction.doc_type, result.extraction.issues) == ("invoice", [])
    assert not act(session, x, "correct", fields=FIELD_VALUES, doc_type=DocType.INVOICE).changed


def test_correct_without_a_change_is_invalid(session):
    x = add_extraction(session)
    for fields in ({}, {"total": FIELD_VALUES["total"]}, {"vendor": "a\x00"}):
        with pytest.raises(InvalidInput):
            act(session, x, "correct", fields=fields)
    assert fresh(session, x).status == "needs_review"


def test_audit_names_corrected_fields_but_no_value(session):
    x = add_extraction(session)
    new = {"vendor": "Beta Trading", "total": "987.65", "due_date": None}
    act(session, x, "correct", fields=new)
    [row] = audit_rows(session)
    assert row.payload["corrected_fields"] == ["vendor", "due_date", "total"]
    text = json.dumps(row.payload)
    for value in [*FIELD_VALUES.values(), *filter(None, new.values()), "invoice.pdf"]:
        assert value not in text


def test_reject_reason_is_masked_in_the_audit_row_and_capped(session):
    x = add_extraction(session)
    for reason in (" ", "x" * 1001, "a\x00b"):
        with pytest.raises(InvalidInput):
            act(session, x, "reject", reason=reason)
    reason = "Ask maria.lopez@example.com or +1 415 555 0134"
    assert act(session, x, "reject", reason=reason).extraction.rejection_reason == reason
    [row] = audit_rows(session)
    assert "maria.lopez" not in row.payload["reason"] and "555" not in row.payload["reason"]


def test_correct_without_the_corrected_doc_type_is_not_a_repeat(session):
    x = add_extraction(session, doc_type="quote")
    act(session, x, "correct", doc_type=DocType.INVOICE)
    for version in (1, 2):
        with pytest.raises(Conflict):
            act(session, x, "correct", version=version)
    assert not act(session, x, "correct", doc_type=DocType.INVOICE).changed
    assert fresh(session, x).version == 2 and len(audit_rows(session)) == 1


# --- reopen -------------------------------------------------------------------------------------


def validated(session):
    return add_extraction(session, status="validated", issues=())


def test_reopen_queues_a_validated_extraction_and_audits_no_value(session):
    x = validated(session)
    result = act(session, x, "reopen")
    row = result.extraction
    assert result.changed and (row.status, row.version) == ("needs_review", 2)
    assert row.reviewed_by == REVIEWER and row.fields == row.original_fields
    [audit] = audit_rows(session)
    assert (audit.action, audit.actor) == ("extraction.reopen", REVIEWER)
    assert audit.payload == {
        "org_id": ORG,
        "extraction_id": str(x.id),
        "document_id": str(x.document_id),
        "from_status": "validated",
        "to_status": "needs_review",
        "from_version": 1,
        "version": 2,
    }


@pytest.mark.parametrize("version", [1, 2, 7])
def test_repeat_reopen_is_a_no_op_whatever_version_it_expects(session, version):
    """As for approve and correct: a repeat is settled before the version is looked at."""
    x = validated(session)
    act(session, x, "reopen")
    again = act(session, x, "reopen", reviewer=OTHER_REVIEWER, version=version)
    assert not again.changed and again.extraction.version == 2
    assert again.extraction.reviewed_by == REVIEWER and len(audit_rows(session)) == 1


@pytest.mark.parametrize("status", ["needs_review", "approved", "corrected", "rejected"])
def test_reopen_needs_a_validated_extraction(session, status):
    x = add_extraction(session, status=status)
    with pytest.raises(Conflict):
        act(session, x, "reopen")
    row = fresh(session, x)
    assert (row.status, row.version, row.reviewed_by) == (status, 1, None)
    assert audit_rows(session) == []


def test_reopen_checks_the_version_and_the_org(session):
    x = validated(session)
    with pytest.raises(Conflict):
        act(session, x, "reopen", version=7)
    with pytest.raises(NotFound):
        act(session, x, "reopen", org=OTHER_ORG)
    assert fresh(session, x).status == "validated" and audit_rows(session) == []


def test_reopen_that_lost_the_race_is_a_no_op(session, monkeypatch):
    x = validated(session)
    original = service._write

    def reopened_meanwhile(s, *args, **kwargs):
        monkeypatch.setattr(service, "_write", original)
        s.execute(
            Extraction.__table__.update().values(status="needs_review", version=2, reviewed_by=OTHER_REVIEWER)
        )
        s.commit()
        return original(s, *args, **kwargs)

    monkeypatch.setattr(service, "_write", reopened_meanwhile)
    assert not act(session, x, "reopen").changed
    assert audit_rows(session) == []


@pytest.mark.parametrize("action", TARGET)
def test_a_reopened_extraction_can_be_reviewed(session, action):
    x = validated(session)
    act(session, x, "reopen")
    row = act(session, x, action, version=2).extraction
    assert (row.status, row.version) == (TARGET[action], 3)


def test_reopen_leaves_sent_drafts_alone(session):
    x = validated(session)
    message = session.scalars(select(MessageAttachment.message_id)).one()
    draft = add_draft(session, status="sent", sent_at=NOW)
    draft.message_id = message  # the reply to the message that carried this document
    session.commit()

    def snapshot():
        session.expire_all()
        row = session.get(DraftRecord, draft.id)
        return {c.name: getattr(row, c.name) for c in DraftRecord.__table__.columns}

    before = snapshot()
    act(session, x, "reopen")
    assert snapshot() == before
    assert [a.action for a in audit_rows(session)] == ["extraction.reopen"]


# --- races --------------------------------------------------------------------------------------


def race(engine, monkeypatch, *actions):
    """Both reviewers load the same version before either writes. Returns (results, conflicts)."""
    with new_session(engine) as s:
        x = add_extraction(s)
    barrier = threading.Barrier(len(actions), timeout=10)
    results, conflicts, errors = [], [], []
    original = service._write

    def loaded_then_wait(session, *args, **kwargs):
        barrier.wait()
        return original(session, *args, **kwargs)

    monkeypatch.setattr(service, "_write", loaded_then_wait)

    def run(action, reviewer):
        try:
            with new_session(engine) as s:
                results.append(act(s, x, action, reviewer=reviewer).changed)
        except Conflict as exc:
            conflicts.append(exc)
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(a, r))
        for a, r in zip(actions, (REVIEWER, OTHER_REVIEWER), strict=True)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    with new_session(engine) as s:
        assert fresh(s, x).version == 2 and len(audit_rows(s)) == 1
    return results, conflicts


def race_approve_and_reject(engine, monkeypatch):
    results, conflicts = race(engine, monkeypatch, "approve", "reject")
    assert results == [True] and len(conflicts) == 1


def race_same_action(engine, monkeypatch, action):
    """The loser asked for what the winner did: a no-op, not a conflict."""
    results, conflicts = race(engine, monkeypatch, action, action)
    assert sorted(results) == [False, True] and conflicts == []


@pytest.mark.parametrize("round_", range(3))
def test_simultaneous_approve_and_reject_have_one_winner(tmp_path, round_):
    """SQLite takes one lock per database, so here the loser sees the new row when it loads.
    The Postgres suite forces both to load first."""
    engine = _sqlite_engine(f"sqlite+pysqlite:///{tmp_path / 'x.db'}", begin="BEGIN IMMEDIATE")
    Base.metadata.create_all(engine)
    with new_session(engine) as s:
        x = add_extraction(s)
    barrier = threading.Barrier(2, timeout=10)
    won, lost = [], []

    def run(action):
        with new_session(engine) as s:
            barrier.wait()
            try:
                won.append(act(s, x, action))
            except Conflict:
                lost.append(action)

    threads = [threading.Thread(target=run, args=(a,)) for a in ("approve", "reject")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    with new_session(engine) as s:
        assert len(won) == len(lost) == 1 and len(audit_rows(s)) == 1
        assert fresh(s, x).version == 2
    engine.dispose()


@pytest.mark.parametrize(("second", "expected"), [("approve", "no-op"), ("reject", "conflict")])
def test_row_changed_between_load_and_write(session, monkeypatch, second, expected):
    """The zero-rows path, without threads: another reviewer approves after this one has loaded."""
    x = add_extraction(session)
    original = service._write

    def approved_meanwhile(s, *args, **kwargs):
        monkeypatch.setattr(service, "_write", original)
        s.execute(Extraction.__table__.update().values(status="approved", version=2))
        s.commit()  # the loaded object stays stale: expire_on_commit is off
        return original(s, *args, **kwargs)

    monkeypatch.setattr(service, "_write", approved_meanwhile)
    if expected == "conflict":
        with pytest.raises(Conflict):
            act(session, x, second)
    else:
        assert not act(session, x, second).changed
    assert audit_rows(session) == []
