"""An org's plan (task 2.3, ADR 0027): counting messages against the monthly cap, sending an owner
to Stripe, and applying what Stripe says back.

No call to Stripe is made inside a database transaction."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.audit import record
from app.db.models import Message, Org, StripeEvent, Subscription, Usage
from app.db.org import bind_org
from app.domain.billing import (
    can_checkout,
    cap_for,
    checkout_key,
    customer_key,
    has_ended,
    has_room,
    is_pro,
    period_of,
)
from app.domain.ids import is_valid_org_id
from app.domain.notices import NoticeType
from app.payments.base import PaymentGateway, WebhookEvent
from app.services.notices import queue_invoice_notices
from app.services.review import utc

log = logging.getLogger(__name__)
ACTOR = "system:stripe"
HANDLED_EVENTS = frozenset(
    {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    }
)
# Only for the notice to owners: the plan itself follows the subscription events.
INVOICE_EVENTS = {
    "invoice.paid": NoticeType.INVOICE_PAID,
    "invoice.payment_failed": NoticeType.INVOICE_FAILED,
}
APPLIED, DUPLICATE, IGNORED = "applied", "duplicate", "ignored"

# The first key of a two-key advisory lock: not the knowledge base's, nor the demo's one-key lock.
_LOCK_CLASS = 0x5553


@dataclass(frozen=True)
class OverCap:
    used: int
    cap: int


def _lock_org(session: Session, org_id: str) -> None:
    """Until the transaction ends, so that two messages cannot both take the last place."""
    if session.get_bind().dialect.name == "postgresql":
        statement = text("SELECT pg_advisory_xact_lock(:class, hashtext(:org))")
        session.execute(statement, {"class": _LOCK_CLASS, "org": org_id})


def count_message(session: Session, org_id: str, message_id: uuid.UUID, at: datetime) -> OverCap | None:
    """None if the message may be processed: counted now, counted before, or the org is not
    metered. Only an org with a row in `orgs` is metered; demo visitors have none. The session is
    bound to the org, the caller has claimed the message in this transaction, and it commits, or
    rolls back on OverCap."""
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        return None
    counted = select(Usage.id).where(Usage.org_id == org_id, Usage.message_id == message_id)
    if session.scalar(counted) is not None:
        return None
    _lock_org(session, org_id)
    period = period_of(at)
    used = _used(session, org_id, period)
    cap = cap_for(session.scalar(select(Subscription.status).where(Subscription.org_id == org_id)))
    if not has_room(used, cap):
        return OverCap(used, cap)
    session.add(Usage(org_id=org_id, message_id=message_id, period=period))
    session.flush()
    return None


def _used(session: Session, org_id: str, period: str) -> int:
    query = select(func.count()).select_from(Usage)
    return session.scalar(query.where(Usage.org_id == org_id, Usage.period == period))


def has_room_for_new(session: Session, org_id: str, at: datetime) -> bool:
    """Whether a message not counted yet could be counted now. Writes nothing."""
    if session.scalar(select(Org.org_id).where(Org.org_id == org_id)) is None:
        return True
    plan = current_plan(session, org_id, at)
    return has_room(plan.used, plan.cap)


@dataclass(frozen=True)
class Plan:
    status: str | None
    used: int
    cap: int
    period: str
    has_customer: bool


def current_plan(session: Session, org_id: str, at: datetime) -> Plan:
    row = session.get(Subscription, org_id)
    period = period_of(at)
    status = row.status if row else None
    return Plan(
        status=status,
        used=_used(session, org_id, period),
        cap=cap_for(status),
        period=period,
        has_customer=bool(row and row.stripe_customer_id),
    )


def customer_of(session: Session, org_id: str) -> str | None:
    query = select(Subscription.stripe_customer_id).where(Subscription.org_id == org_id)
    return session.scalar(query)


def counted_messages(session: Session, org_id: str) -> set[uuid.UUID]:
    """The messages of the org that are counted already, and so may run again at the cap."""
    return set(session.scalars(select(Usage.message_id).where(Usage.org_id == org_id)))


def waiting_messages(session: Session, org_id: str) -> int:
    """The org's messages that no run will take while it is at the cap: `new` and not counted."""
    counted = select(Usage.id).where(Usage.org_id == org_id, Usage.message_id == Message.id)
    query = select(func.count()).select_from(Message)
    return session.scalar(
        query.where(Message.org_id == org_id, Message.triage_status == "new", ~counted.exists())
    )


class Refused(Exception):
    """Why no Checkout can be started. Safe to show."""


def start_checkout(
    session: Session,
    gateway: PaymentGateway,
    *,
    org_id: str,
    actor: str,
    price_id: str,
    base_url: str,
) -> str:
    """The URL of the org's Checkout page. One org cannot end up with two subscriptions: the
    customer and the session are made with idempotency keys, and an open session is used again."""
    row = session.get(Subscription, org_id)
    status = row.status if row else None
    if not can_checkout(status):
        if is_pro(status):
            raise Refused("this organization is already on Pro")
        raise Refused("there is a subscription already; use the billing portal")
    customer = row.stripe_customer_id if row else None
    previous = row.checkout_session_id if row else None
    subscription = row.stripe_subscription_id if row else None
    created_at = utc(session.scalar(select(Org.created_at).where(Org.org_id == org_id)))
    session.rollback()

    if customer is None:
        customer = gateway.create_customer(org_id, idempotency_key=customer_key(org_id, created_at))
        customer = _store_customer(session, org_id, customer, actor)
    if previous:
        old = gateway.get_checkout_session(previous)
        if old.status == "open" and old.url:
            return old.url
        ended = has_ended(status) and old.subscription_id == subscription
        if old.status == "complete" and not ended:
            raise Refused("a payment is being confirmed; reload in a moment")
    new = gateway.create_checkout_session(
        customer,
        org_id,
        # The same for two clicks that saw the same state, so that Stripe makes one session.
        idempotency_key=checkout_key(org_id, created_at, previous, price_id, base_url),
        success_url=f"{base_url}/billing?checkout=success",
        cancel_url=f"{base_url}/billing",
    )
    stored = _store_session(session, org_id, previous, new.id, actor)
    if stored != new.id:  # another request got there first
        gateway.expire_checkout_session(new.id)
        new = gateway.get_checkout_session(stored)
    if not new.url or new.status != "open":
        raise Refused("that payment page is closed; try again")
    return new.url


def _billing_record(session: Session, org_id: str, actor: str, action: str, **refs) -> None:
    refs = {"org_id": org_id, **refs}
    record(session, actor=actor, action=action, entity=f"org:{org_id}", refs=refs)


def _store_customer(session: Session, org_id: str, customer: str, actor: str) -> str:
    """The org's customer id: this one, or the one another request stored first."""
    for _ in range(2):
        row = session.get(Subscription, org_id, with_for_update=True)
        if row is not None and row.stripe_customer_id:
            stored = row.stripe_customer_id
            session.rollback()
            return stored
        try:
            if row is None:
                session.add(Subscription(org_id=org_id, stripe_customer_id=customer))
            else:
                row.stripe_customer_id = customer
            _billing_record(session, org_id, actor, "billing.customer_created")
            session.commit()
            return customer
        except IntegrityError:
            session.rollback()  # the row appeared meanwhile: read it
    raise Refused("billing changed meanwhile; try again")


def _store_session(session: Session, org_id: str, previous: str | None, new: str, actor: str) -> str:
    """The org's Checkout Session id after this: `new` only if `previous` was still the one."""
    unchanged = Subscription.checkout_session_id == previous  # IS NULL for None
    done = session.execute(
        update(Subscription).where(Subscription.org_id == org_id, unchanged).values(checkout_session_id=new)
    )
    if done.rowcount == 1:
        _billing_record(session, org_id, actor, "billing.checkout_started")
        session.commit()
        return new
    session.rollback()
    stored = session.scalar(select(Subscription.checkout_session_id).where(Subscription.org_id == org_id))
    session.rollback()
    return stored or new


def handle_event(
    session: Session,
    gateway: PaymentGateway,
    event: WebhookEvent,
    now: Callable[[], datetime],
    *,
    notices: bool = False,
) -> str:
    """Apply a verified test-mode event: APPLIED, DUPLICATE or IGNORED. The state comes from a new
    fetch, not from the event, whose order Stripe does not promise. An event is stored as handled
    only with its effect, so a failure (GatewayError, or the database's) is retried by Stripe.
    An invoice event changes no state and only queues emails, if `notices` says they are set up."""

    def ignored() -> str:
        session.rollback()
        log.warning("stripe event ignored: %s %s", event.id, event.type)
        return IGNORED

    notice = INVOICE_EVENTS.get(event.type) if notices else None
    if event.type not in HANDLED_EVENTS and notice is None:
        return IGNORED
    org_id, customer = event.org_id, event.customer_id
    if not (org_id and is_valid_org_id(org_id) and customer and event.subscription_id):
        return ignored()
    bind_org(session, org_id)
    known = session.scalar(select(Subscription.stripe_customer_id).where(Subscription.org_id == org_id))
    if known != customer:
        return ignored()
    if session.get(StripeEvent, event.id) is not None:
        session.rollback()
        return DUPLICATE
    session.rollback()
    if notice is not None:
        return _invoice(session, event, org_id, notice, now()) if event.invoice_id else ignored()

    retrieved_at = now()  # before the fetch: a slow old answer must not look newer
    state = gateway.get_subscription(event.subscription_id)
    if state.customer_id != customer or state.livemode:
        return ignored()

    if not _first_time(session, event, org_id):
        return DUPLICATE
    row = session.get(Subscription, org_id, with_for_update=True, populate_existing=True)
    newer = row.retrieved_at is None or retrieved_at > utc(row.retrieved_at)
    # A subscription that is not Pro never takes the place of another one that is.
    replaces_pro = (
        not is_pro(state.status) and is_pro(row.status) and row.stripe_subscription_id not in (None, state.id)
    )
    applied = newer and not replaces_pro
    if applied:
        row.stripe_subscription_id = state.id
        row.status = state.status[:32]
        row.retrieved_at = retrieved_at
    _billing_record(
        session,
        org_id,
        ACTOR,
        "billing.subscription",
        type=event.type,
        status=state.status[:32],
        applied=applied,
    )
    session.commit()
    return APPLIED


def _first_time(session: Session, event: WebhookEvent, org_id: str) -> bool:
    """Store the event in this transaction. False, and rolled back: another request was first."""
    try:
        session.add(StripeEvent(event_id=event.id, org_id=org_id, type=event.type))
        session.flush()
    except IntegrityError:
        session.rollback()
        return False
    return True


def _invoice(session: Session, event: WebhookEvent, org_id: str, notice: NoticeType, at: datetime) -> str:
    if not _first_time(session, event, org_id):
        return DUPLICATE
    queued = queue_invoice_notices(
        session,
        org_id=org_id,
        notice=notice,
        invoice_id=event.invoice_id,
        attempt=event.payment_attempt,
        now=at,
    )
    status = "paid" if notice is NoticeType.INVOICE_PAID else "failed"
    _billing_record(session, org_id, ACTOR, "billing.invoice", type=event.type, status=status, queued=queued)
    session.commit()
    return APPLIED
