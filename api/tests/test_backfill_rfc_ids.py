"""Backfill of `messages.rfc_message_id` for demo messages stored before migration 0004 (#66)."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Message
from app.mail.fixtures import SEED_EMAILS
from app.services.backfill import backfill_rfc_message_ids
from tests.factories import ORG, OTHER_ORG, audit_rows

MESSAGES = [s.message for s in SEED_EMAILS]


def store(session, org, m, *, rfc="unset", provider="fake"):
    session.add(
        Message(
            org_id=org,
            provider=provider,
            provider_id=m.provider_id,
            thread_id=m.thread_id,
            sender=m.sender,
            subject=m.subject,
            body=m.body,
            received_at=m.received_at,
            rfc_message_id=None if rfc == "unset" else rfc,
        )
    )
    session.commit()


def rfc(session, org, m):
    return session.scalar(
        select(Message.rfc_message_id).where(Message.org_id == org, Message.provider_id == m.provider_id)
    )


def run(session, org=ORG):
    return backfill_rfc_message_ids(session, org_id=org, provider="fake", messages=MESSAGES)


def test_fills_a_missing_id_from_the_fixture(session):
    store(session, ORG, MESSAGES[0])
    result = run(session)
    assert result.updated == 1 and rfc(session, ORG, MESSAGES[0]) == MESSAGES[0].rfc_message_id


def test_never_overwrites_an_existing_id_and_a_rerun_changes_nothing(session):
    store(session, ORG, MESSAGES[0], rfc="<kept@mail.example.com>")
    store(session, ORG, MESSAGES[1])
    first = run(session)
    second = run(session)
    assert (first.updated, second.updated) == (1, 0)
    assert rfc(session, ORG, MESSAGES[0]) == "<kept@mail.example.com>"
    assert rfc(session, ORG, MESSAGES[1]) == MESSAGES[1].rfc_message_id


def test_does_not_touch_another_org_or_another_provider(session):
    store(session, OTHER_ORG, MESSAGES[0])
    store(session, ORG, MESSAGES[1], provider="gmail")
    assert run(session).updated == 0
    assert rfc(session, OTHER_ORG, MESSAGES[0]) is None
    assert rfc(session, ORG, MESSAGES[1]) is None


def test_audit_holds_counts_only(session):
    store(session, ORG, MESSAGES[0])
    run(session)
    [row] = audit_rows(session, "backfill.rfc_message_id")
    assert row.payload["updated"] == 1 and row.payload["org_id"] == ORG
    assert "mail.example.com" not in str(row.payload)
