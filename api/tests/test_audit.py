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
