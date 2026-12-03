from decimal import Decimal

from sqlalchemy import select

from app.db.audit import record
from app.db.models import AuditLog


def test_record_masks_and_keeps_llm_fields(session):
    record(
        session,
        actor="cindy@example.com",
        action="llm.classify",
        entity="message:123",
        payload={"prompt": "call +1 (415) 555-0134", "n": 2},
        model="claude-haiku-5-5",
        tokens=321,
        cost_usd=0.00042,
        latency_ms=850,
    )
    session.commit()
    row = session.scalars(select(AuditLog)).one()
    assert row.actor == "c***@example.com"
    assert row.payload == {"prompt": "call *********34", "n": 2}
    assert (row.model, row.tokens, row.latency_ms) == ("claude-haiku-5-5", 321, 850)
    assert row.cost_usd == Decimal("0.000420")
    assert row.created_at is not None


def test_refs_are_stored_unmasked_and_win_on_clash(session):
    msg_id = "12345678-abcd-4def-8abc-def012345678"  # the masker would turn this into ******78-...
    record(
        session,
        actor="system",
        action="mail.fetch",
        entity=f"message:{msg_id}",
        payload={"note": "from jane@example.com", "count": "free text"},
        refs={"message_ids": (msg_id,), "count": 3},
    )
    session.commit()
    row = session.scalars(select(AuditLog)).one()
    assert row.entity == f"message:{msg_id}"
    assert row.payload == {"note": "from j***@example.com", "count": 3, "message_ids": [msg_id]}


def test_refs_reject_nested_objects(session):
    import pytest

    with pytest.raises(TypeError):
        record(session, actor="system", action="x", entity="y", refs={"bad": {"email": "a@example.com"}})


def test_refs_refuse_strings_the_masker_would_change(session):
    import pytest

    for bad in ("jane@example.com", "+1 (415) 555-0134", "A12345678"):
        with pytest.raises(ValueError, match="looks like PII") as exc:
            record(session, actor="system", action="x", entity="y", refs={"v": bad})
        assert bad not in str(exc.value)  # the error must not echo the PII
        with pytest.raises(ValueError):
            record(session, actor="system", action="x", entity="y", refs={"v": ["ok", bad]})


def test_refs_allow_uuids_slugs_and_iso_timestamps(session):
    record(
        session,
        actor="system",
        action="x",
        entity="y",
        refs={
            "id": "12345678-abcd-4def-8abc-def012345678",  # the masker would change it; UUID-shaped
            "org_id": "acme-plumbing",
            "since": "2026-11-01T00:00:00+00:00",
            "error": "ConnectionError",
        },
    )
    session.commit()
