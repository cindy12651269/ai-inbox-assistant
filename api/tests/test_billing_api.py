"""Billing API and webhook (task 2.3, ADR 0027): a fake gateway, real signature checks, no Stripe."""

from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest
import stripe
from sqlalchemy import select

from app.api.billing import get_payments
from app.config import Settings
from app.db.models import Org, StripeEvent, Subscription
from app.db.org import bind_org
from app.main import create_app
from app.payments.base import CheckoutSession, GatewayError, SubscriptionState
from tests.factories import NOW, ORG
from tests.signin import ANA, Keys, add_test_members, bearer, client_for

SECRET = "whsec_test_only"
ENV = {
    "STRIPE_SECRET_KEY": "sk_test_x",
    "STRIPE_WEBHOOK_SECRET": SECRET,
    "STRIPE_PRICE_PRO": "price_x",
    "APP_BASE_URL": "http://localhost:3000",
}


class Gateway:
    def __init__(self):
        self.customers, self.sessions, self.subscriptions, self.down = {}, {}, {}, False

    def create_customer(self, org_id, *, idempotency_key):
        return self.customers.setdefault(idempotency_key, "cus_1")

    def create_checkout_session(self, customer_id, org_id, *, idempotency_key, **urls):
        new = CheckoutSession(f"cs_{len(self.sessions) + 1}", "open", "https://pay.test/1")
        return self.sessions.setdefault(idempotency_key, new)

    def get_checkout_session(self, session_id):
        return next(s for s in self.sessions.values() if s.id == session_id)

    def get_subscription(self, subscription_id):
        if self.down:
            raise GatewayError("APIConnectionError")
        status = self.subscriptions[subscription_id]
        return SubscriptionState(subscription_id, "cus_1", status, False)


@pytest.fixture
def world(engine):
    from app.db.session import make_sessionmaker

    factory = make_sessionmaker(engine)
    add_test_members(engine)
    with factory() as s:
        bind_org(s, ORG)
        s.get(Org, ORG)
        s.execute(Org.__table__.select())
        from app.db.models import Member

        s.get(Member, ANA).role = "owner"
        s.commit()
    client = client_for(factory, Keys(), **ENV)
    gateway = Gateway()
    client.app.dependency_overrides[get_payments] = lambda: gateway
    return client, gateway, factory


def _upgrade(client):
    return client.post("/billing/checkout", headers=bearer())


def _send(client, event_id="evt_1", sub="sub_1", *, livemode=False, secret=SECRET, at=None, sign=True):
    obj = {"id": sub, "customer": "cus_1", "metadata": {"org_id": ORG}}
    event = {"id": event_id, "object": "event", "type": "customer.subscription.updated"}
    payload = json.dumps({**event, "livemode": livemode, "data": {"object": obj}})
    header = stripe.WebhookSignature.generate_signature_header(payload, secret, at)
    headers = {"Stripe-Signature": header} if sign else {}
    return client.post("/billing/webhook", content=payload, headers=headers)


def _rows(factory, model):
    with factory() as s:
        bind_org(s, ORG)
        return list(s.scalars(select(model)))


@pytest.mark.parametrize(
    "kwargs", [{"secret": "whsec_other"}, {"sign": False}, {"at": int(time.time()) - 600}]
)
def test_a_bad_missing_or_old_signature_is_refused(world, kwargs):
    client, _, factory = world
    _upgrade(client)
    assert _send(client, **kwargs).status_code == 400
    assert _rows(factory, StripeEvent) == []


def test_a_live_event_and_a_live_key_are_refused(world):
    client, _, factory = world
    _upgrade(client)
    assert _send(client, livemode=True).status_code == 400
    assert _rows(factory, StripeEvent) == []
    with pytest.raises(ValueError, match="test-mode"):
        Settings.from_env({"STRIPE_SECRET_KEY": "sk_live_x"})


def test_a_double_click_makes_one_customer_and_one_session(world):
    client, gateway, factory = world
    first, second = _upgrade(client), _upgrade(client)
    assert first.status_code == second.status_code == 200 and first.json() == second.json()
    assert len(gateway.customers) == len(gateway.sessions) == len(_rows(factory, Subscription)) == 1


def test_a_duplicate_event_does_nothing(world):
    client, gateway, factory = world
    _upgrade(client)
    gateway.subscriptions["sub_1"] = "active"
    assert _send(client).json() == {"result": "applied"}
    assert client.get("/billing", headers=bearer()).json()["cap"] == 1000
    gateway.subscriptions["sub_1"] = "canceled"
    assert _send(client).json() == {"result": "duplicate"}
    assert _rows(factory, Subscription)[0].status == "active"


def test_an_older_fetch_does_not_replace_a_newer_one(world):
    client, gateway, factory = world
    _upgrade(client)
    gateway.subscriptions["sub_1"] = "canceled"
    _send(client, "evt_new")
    with factory() as s:  # as if the stored answer's fetch had started later than the next one
        bind_org(s, ORG)
        s.get(Subscription, ORG).retrieved_at = NOW + timedelta(hours=1)
        s.commit()
    gateway.subscriptions["sub_1"] = "active"
    _send(client, "evt_old")
    assert _rows(factory, Subscription)[0].status == "canceled"


def test_a_subscription_that_is_not_pro_does_not_replace_a_pro_one(world):
    client, gateway, factory = world
    _upgrade(client)
    gateway.subscriptions.update(sub_1="active", sub_2="incomplete")
    _send(client, "evt_1", "sub_1")
    _send(client, "evt_2", "sub_2")
    [row] = _rows(factory, Subscription)
    assert (row.stripe_subscription_id, row.status) == ("sub_1", "active")


def test_a_failed_fetch_is_a_5xx_and_the_event_is_not_stored(world):
    client, gateway, factory = world
    _upgrade(client)
    gateway.down = True
    assert _send(client).status_code == 502
    assert _rows(factory, StripeEvent) == []


def test_billing_is_not_mounted_in_the_demo():
    env = {"DEMO_MODE": "true", "DEMO_SECRET": "x" * 32, **ENV}
    paths = create_app(Settings.from_env(env)).openapi()["paths"]
    assert not [p for p in paths if p.startswith("/billing")]
