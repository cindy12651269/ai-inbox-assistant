"""Billing API and webhook (task 2.3, ADR 0027): a fake gateway, real signature checks, no Stripe."""

from __future__ import annotations

import itertools
import json
import time
from datetime import timedelta

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.api import deps
from app.api.billing import get_payments
from app.config import Settings
from app.db.models import Member, Message, Org, StripeEvent, Subscription, Usage
from app.db.org import bind_org
from app.domain import billing as rules
from app.main import create_app
from app.payments.base import CheckoutSession, GatewayError, SubscriptionState
from app.services import billing
from tests.factories import NOW, ORG, OTHER_ORG, add_draft
from tests.signin import ANA, BEN, Keys, add_test_members, bearer, client_for

SECRET = "whsec_test_only"
ENV = {
    "STRIPE_SECRET_KEY": "sk_test_x",
    "STRIPE_WEBHOOK_SECRET": SECRET,
    "STRIPE_PRICE_PRO": "price_x",
    "APP_BASE_URL": "http://localhost:3000",
}


class Gateway:
    """As Stripe does it: a repeated idempotency key gets the first answer again, however the object
    has changed since, and is refused with other parameters."""

    def __init__(self):
        self.answers, self.sessions, self.subscriptions, self.down = {}, {}, {}, False
        self.customers = []
        self.price = ENV["STRIPE_PRICE_PRO"]

    def _once(self, key, params, make):
        if key not in self.answers:
            self.answers[key] = (params, make())
        first, answer = self.answers[key]
        if first != params:
            raise GatewayError("IdempotencyError")
        return answer

    def create_customer(self, org_id, *, idempotency_key):
        def make():
            self.customers.append(f"cus_{len(self.customers) + 1}")
            return self.customers[-1]

        return self._once(idempotency_key, (org_id,), make)

    def create_checkout_session(self, customer_id, org_id, *, idempotency_key, **urls):
        def make():
            new = f"cs_{len(self.sessions) + 1}"
            self.sessions[new] = CheckoutSession(new, "open", f"https://pay.test/{new}")
            return self.sessions[new]

        return self._once(idempotency_key, (customer_id, org_id, self.price, urls), make)

    def get_checkout_session(self, session_id):
        return self.sessions[session_id]

    def pay(self, session_id, subscription_id):
        self.sessions[session_id] = CheckoutSession(session_id, "complete", None, subscription_id)
        self.subscriptions[subscription_id] = "active"

    def get_subscription(self, subscription_id):
        if self.down:
            raise GatewayError("APIConnectionError")
        status = self.subscriptions[subscription_id]
        return SubscriptionState(subscription_id, "cus_1", status, False)


@pytest.fixture
def world(app_db):
    """Ana owns ORG; Ben is a reviewer in OTHER_ORG. On Postgres the app connects as inbox_app."""
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    with owner() as s:
        bind_org(s, ORG)
        s.get(Member, ANA).role = "owner"
        s.commit()
    client = client_for(factory, Keys(), **ENV)
    gateway = Gateway()
    client.app.dependency_overrides[get_payments] = lambda: gateway
    return client, gateway, factory


def _upgrade(client):
    return client.post("/billing/checkout", headers=bearer())


def _send(
    client,
    event_id="evt_1",
    sub="sub_1",
    *,
    kind="customer.subscription.updated",
    session_id=None,
    org=ORG,
    customer="cus_1",
    livemode=False,
    secret=SECRET,
    at=None,
    sign=True,
):
    obj = {"id": sub, "customer": customer, "metadata": {"org_id": org}}
    if session_id:  # a Checkout Session event: the subscription is one of its fields
        obj.update(id=session_id, subscription=sub)
        kind = "checkout.session.completed"
    event = {"id": event_id, "object": "event", "type": kind}
    payload = json.dumps({**event, "livemode": livemode, "data": {"object": obj}})
    header = stripe.WebhookSignature.generate_signature_header(payload, secret, at)
    headers = {"Stripe-Signature": header} if sign else {}
    return client.post("/billing/webhook", content=payload, headers=headers)


def _rows(factory, model, org=ORG):
    with factory() as s:
        bind_org(s, org)
        return list(s.scalars(select(model).where(model.org_id == org)))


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
    assert len(gateway.answers) == 2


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


def test_upgrade_cancel_and_upgrade_again_gives_a_new_session(world):
    client, gateway, factory = world
    ticks = itertools.count()  # each fetch starts later than the one before
    client.app.dependency_overrides[deps.get_clock] = lambda: lambda: NOW + timedelta(seconds=next(ticks))
    first = _upgrade(client).json()["url"]
    gateway.pay("cs_1", "sub_1")
    assert _send(client, "evt_paid", session_id="cs_1").json() == {"result": "applied"}
    assert client.get("/billing", headers=bearer()).json()["plan"] == "pro"
    assert _upgrade(client).status_code == 409

    gateway.subscriptions["sub_1"] = "canceled"
    _send(client, "evt_gone", kind="customer.subscription.deleted")
    assert client.get("/billing", headers=bearer()).json()["can_upgrade"] is True

    again = _upgrade(client)
    assert again.status_code == 200 and again.json()["url"] != first
    assert _rows(factory, Subscription)[0].checkout_session_id == "cs_2"


@pytest.mark.parametrize("status", ["incomplete", "unpaid", "paused"])
def test_a_status_that_checkout_refuses_cannot_upgrade(world, status):
    client, gateway, _ = world
    _upgrade(client)
    gateway.subscriptions["sub_1"] = status
    _send(client)
    plan = client.get("/billing", headers=bearer()).json()
    assert (plan["can_upgrade"], plan["can_manage"]) == (False, True)
    assert _upgrade(client).status_code == 409


def test_an_org_made_again_under_the_same_id_uses_new_keys(world, app_db):
    client, gateway, factory = world
    first = _upgrade(client).json()["url"]
    with app_db[1]() as s:  # as a reset of the local database does; Stripe keeps its keys
        bind_org(s, ORG)
        s.delete(s.get(Subscription, ORG))
        s.get(Org, ORG).created_at = NOW + timedelta(days=1)
        s.commit()
    again = _upgrade(client)
    assert again.status_code == 200 and again.json()["url"] != first
    assert _rows(factory, Subscription)[0].stripe_customer_id == "cus_2"


@pytest.mark.parametrize("name", ["STRIPE_PRICE_PRO", "APP_BASE_URL"])
def test_a_changed_price_or_base_url_does_not_hit_the_old_key(world, name):
    client, gateway, factory = world
    _upgrade(client)
    # The first session was made, but its id never reached the database.
    with factory() as s:
        bind_org(s, ORG)
        s.get(Subscription, ORG).checkout_session_id = None
        s.commit()
    changed = {"STRIPE_PRICE_PRO": "price_new", "APP_BASE_URL": "https://new.test"}[name]
    settings = Settings.from_env({**ENV, name: changed})
    client.app.dependency_overrides[deps.get_settings] = lambda: settings
    gateway.price = settings.stripe_price_pro
    assert _upgrade(client).status_code == 200
    assert len(gateway.sessions) == 2


def test_a_reviewer_may_not_open_checkout_or_the_portal(world):
    client, gateway, _ = world
    for path in ("/billing/checkout", "/billing/portal"):
        assert client.post(path, headers=bearer(BEN)).status_code == 403
    assert gateway.answers == {}


@pytest.mark.parametrize(("org", "customer"), [(ORG, "cus_other"), (OTHER_ORG, "cus_1")])
def test_an_event_for_another_orgs_customer_changes_nothing(world, app_db, org, customer):
    client, gateway, factory = world
    _upgrade(client)
    with app_db[1]() as s:
        bind_org(s, OTHER_ORG)
        s.add(Subscription(org_id=OTHER_ORG, stripe_customer_id="cus_other"))
        s.commit()
    gateway.subscriptions["sub_1"] = "active"
    response = _send(client, org=org, customer=customer)
    assert (response.status_code, response.json()) == (200, {"result": "ignored"})
    for name in (ORG, OTHER_ORG):
        [row] = _rows(factory, Subscription, name)
        assert (row.status, row.stripe_subscription_id) == ("none", None)
        assert _rows(factory, StripeEvent, name) == []


def test_a_database_failure_is_a_5xx_and_the_event_is_not_stored(world, monkeypatch):
    client, gateway, factory = world
    _upgrade(client)
    gateway.subscriptions["sub_1"] = "active"

    def fail(*args, **kwargs):  # after the event id and the new state are in the transaction
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    with monkeypatch.context() as patch:
        patch.setattr(billing, "record", fail)
        assert _send(TestClient(client.app, raise_server_exceptions=False)).status_code == 500
    assert _rows(factory, StripeEvent) == []
    assert _rows(factory, Subscription)[0].status == "none"
    assert _send(client).json() == {"result": "applied"}  # Stripe's retry


def _message(org, key, status="new"):
    return Message(
        org_id=org,
        provider="fake",
        provider_id=key,
        thread_id=key,
        sender="customer@example.com",
        subject="Question",
        body="Where is my order?",
        received_at=NOW,
        triage_status=status,
    )


def test_at_the_cap_only_the_orgs_own_uncounted_new_messages_are_waiting(world, app_db, monkeypatch):
    client, _, _ = world
    with app_db[1]() as s:
        bind_org(s, ORG)
        rows = [_message(ORG, "a"), _message(ORG, "b"), _message(ORG, "retry")]
        rows.append(_message(ORG, "done", "drafted"))
        s.add_all(rows)
        s.commit()
        counted = rows[2].id  # counted already: it runs again at the cap
        s.add(Usage(org_id=ORG, message_id=counted, period="2026-12"))
        s.commit()
        bind_org(s, OTHER_ORG)
        s.add(_message(OTHER_ORG, "theirs"))
        s.commit()
    plan = client.get("/billing", headers=bearer()).json()
    assert (plan["used"], plan["waiting"]) == (1, 0)  # below the cap nothing waits
    monkeypatch.setattr(rules, "FREE_CAP", 1)
    assert client.get("/billing", headers=bearer()).json()["waiting"] == 2
    monkeypatch.setattr(rules, "FREE_CAP", 0)
    assert client.get("/billing", headers=bearer(BEN)).json()["waiting"] == 1


def test_an_existing_draft_is_still_approved_and_sent_at_the_cap(world, app_db, monkeypatch, fake_provider):
    client, _, _ = world
    client.app.dependency_overrides[deps.get_provider] = lambda: fake_provider
    with app_db[1]() as s:
        bind_org(s, ORG)
        draft = add_draft(s, org_id=ORG)
    monkeypatch.setattr(rules, "FREE_CAP", 0)
    assert client.get("/billing", headers=bearer()).json()["cap"] == 0
    path = f"/drafts/{draft.id}"
    approved = client.post(f"{path}/approve", json={"expected_version": 1}, headers=bearer())
    assert approved.status_code == 200, approved.text
    sent = client.post(f"{path}/send", json={"expected_version": 2}, headers=bearer())
    assert sent.status_code == 200, sent.text


def test_the_plan_says_whether_billing_is_set_up(world):
    client, _, _ = world
    assert client.get("/billing", headers=bearer()).json()["configured"] is True
    client.app.dependency_overrides[deps.get_settings] = lambda: Settings.from_env({})
    plan = client.get("/billing", headers=bearer()).json()
    assert (plan["configured"], plan["can_upgrade"], plan["cap"]) == (False, False, 50)


def test_billing_is_not_mounted_in_the_demo():
    env = {"DEMO_MODE": "true", "DEMO_SECRET": "x" * 32, **ENV}
    paths = create_app(Settings.from_env(env)).openapi()["paths"]
    assert not [p for p in paths if p.startswith("/billing")]
