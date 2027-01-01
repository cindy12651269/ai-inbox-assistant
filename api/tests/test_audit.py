from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.audit import ACTOR_MAX, record
from app.db.models import AuditLog
from app.db.org import bind_org
from app.domain.pii import mask_for_log

DIGITS_UUID = "12345678-1234-1234-1234-123456789012"  # a real UUID may hold no letter a-f


@pytest.fixture
def session(session):
    bind_org(session, "acme")  # every audit row needs an org
    return session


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
            "org_id": "acme",
            "since": "2026-11-01T00:00:00+00:00",
            "error": "ConnectionError",
        },
    )
    session.commit()


def test_typed_refs_round_trip_property(session):
    """Random UUIDs, UTC datetimes with microseconds and ints come back from the audit row intact.

    Datetimes are stored at whole-second precision by design; masking must never touch any of them.
    """
    import random
    import uuid
    from datetime import UTC, datetime, timedelta

    rng = random.Random(1303)
    start = datetime(1970, 1, 1, tzinfo=UTC)
    cases = []
    for i in range(300):
        u = uuid.UUID(int=rng.getrandbits(128), version=4)
        dt = start + timedelta(seconds=rng.randrange(0, 4_000_000_000), microseconds=rng.randrange(1, 10**6))
        n = rng.randrange(-(10**12), 10**12)
        cases.append((u, dt, n))
        record(
            session,
            actor="system",
            action="prop",
            entity=f"case:{i}",
            refs={"u": u, "dt": dt, "n": n, "us": [u, u], "dts": (dt,)},
        )
    session.commit()

    rows = {r.entity: r.payload for r in session.scalars(select(AuditLog).where(AuditLog.action == "prop"))}
    for i, (u, dt, n) in enumerate(cases):
        p = rows[f"case:{i}"]
        assert uuid.UUID(p["u"]) == u and p["us"] == [str(u), str(u)]
        assert datetime.fromisoformat(p["dt"]) == dt.replace(microsecond=0)
        assert p["dt"].endswith("+00:00") and "." not in p["dt"]
        assert p["dts"] == [p["dt"]]
        assert p["n"] == n


def test_naive_and_non_utc_datetimes_are_stored_as_utc(session):
    from datetime import datetime, timedelta, timezone

    taipei = timezone(timedelta(hours=8))
    record(
        session,
        actor="system",
        action="tz",
        entity="e",
        refs={
            "naive": datetime(2026, 12, 3, 9, 30, 15, 999),
            "tpe": datetime(2026, 12, 3, 17, 30, 15, tzinfo=taipei),
        },
    )
    session.commit()
    p = session.scalars(select(AuditLog)).one().payload
    assert p["naive"] == p["tpe"] == "2026-12-03T09:30:15+00:00"


def test_pii_guard_only_inspects_plain_strings(session):
    import uuid
    from datetime import UTC, datetime

    import pytest

    # A UUID whose string form trips the masker, and a datetime whose microseconds would too.
    record(
        session,
        actor="system",
        action="x",
        entity="y",
        refs={
            "u": uuid.UUID("12345678-abcd-4def-8abc-def012345678"),
            "dt": datetime(2026, 11, 26, 9, 25, 31, 385874, tzinfo=UTC),
        },
    )
    with pytest.raises(ValueError):
        record(
            session, actor="system", action="x", entity="y", refs={"s": "2026-11-26T09:25:31.385874+00:00"}
        )


def test_a_reviewer_ref_with_a_digits_only_uuid_is_stored_as_it_is(session):
    reviewer = "reviewer:12345678-1234-1234-1234-123456789012"
    record(session, actor="system", action="x", entity="y", refs={"reviewer": reviewer})
    session.commit()
    assert session.scalars(select(AuditLog)).one().payload == {"reviewer": reviewer}


@pytest.mark.parametrize("uuid", [DIGITS_UUID, "12345678-abcd-4def-8abc-def012345678"])
def test_a_reviewer_actor_is_stored_as_it_is(session, uuid):
    actor = f"reviewer:{uuid}"
    record(session, actor=actor, action="x", entity="y")
    session.commit()
    assert session.scalars(select(AuditLog)).one().actor == actor


@pytest.mark.parametrize(
    "actor",
    [
        "jane@example.com",
        "reviewer:jane@example.com",
        "reviewer:0912345678",
        f"customer:{DIGITS_UUID}",
        f"xreviewer:{DIGITS_UUID}",
        f"reviewer:{DIGITS_UUID}3",
        f"reviewer:{DIGITS_UUID} 0912345678",
        f"reviewer:{DIGITS_UUID}\n",
    ],
)
def test_every_other_actor_is_still_masked(session, actor):
    record(session, actor=actor, action="x", entity="y")
    session.commit()
    stored = session.scalars(select(AuditLog)).one().actor
    assert stored == mask_for_log(actor, ACTOR_MAX) != actor
