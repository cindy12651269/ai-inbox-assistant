"""A stand-in for Stripe, for the web app's browser tests (task 2.3). Test only; no network but the
webhooks it posts to the local API.

The Checkout and Portal URLs it answers have Stripe's hosts: the browser tests answer those pages
themselves, then call `pay` or `cancel`, which send events signed as Stripe signs them."""

from __future__ import annotations

import json
import urllib.request

import stripe

from app.payments.base import CheckoutSession, SubscriptionState

SECRET = "whsec_e2e_only"
ENV = {
    "STRIPE_SECRET_KEY": "sk_test_e2e_only",
    "STRIPE_WEBHOOK_SECRET": SECRET,
    "STRIPE_PRICE_PRO": "price_e2e",
}


class FakeStripe:
    def __init__(self, webhook_url: str) -> None:
        self.webhook_url = webhook_url
        self.customers: dict[str, str] = {}  # customer -> org
        self.sessions: dict[str, CheckoutSession] = {}
        self.buyers: dict[str, str] = {}  # session -> customer
        self.subscriptions: dict[str, SubscriptionState] = {}
        self.answers: dict[str, str] = {}  # idempotency key -> id
        self.events = 0

    def create_customer(self, org_id, *, idempotency_key):
        if idempotency_key not in self.answers:
            self.answers[idempotency_key] = f"cus_{len(self.customers) + 1}"
            self.customers[self.answers[idempotency_key]] = org_id
        return self.answers[idempotency_key]

    def create_checkout_session(self, customer_id, org_id, *, idempotency_key, **urls):
        if idempotency_key not in self.answers:
            new = f"cs_{len(self.sessions) + 1}"
            self.sessions[new] = CheckoutSession(new, "open", f"https://checkout.stripe.com/c/pay/{new}")
            self.buyers[new], self.answers[idempotency_key] = customer_id, new
        return self.sessions[self.answers[idempotency_key]]

    def get_checkout_session(self, session_id):
        return self.sessions[session_id]

    def expire_checkout_session(self, session_id):
        self.sessions[session_id] = CheckoutSession(session_id, "expired", None)

    def create_portal_session(self, customer_id, *, return_url):
        return f"https://billing.stripe.com/p/session/{customer_id}"

    def get_subscription(self, subscription_id):
        return self.subscriptions[subscription_id]

    def pay(self, session_id):
        customer, subscription = self.buyers[session_id], f"sub_{len(self.subscriptions) + 1}"
        self.sessions[session_id] = CheckoutSession(session_id, "complete", None, subscription)
        self.subscriptions[subscription] = SubscriptionState(subscription, customer, "active", False)
        self._send("checkout.session.completed", session_id, customer, subscription=subscription)

    def cancel(self, customer_id):
        for found in list(self.subscriptions.values()):
            if found.customer_id == customer_id and found.status == "active":
                self.subscriptions[found.id] = SubscriptionState(found.id, customer_id, "canceled", False)
                self._send("customer.subscription.deleted", found.id, customer_id)

    def _send(self, kind, object_id, customer, **fields):
        self.events += 1
        obj = {"id": object_id, "customer": customer, "metadata": {"org_id": self.customers[customer]}}
        event = {"id": f"evt_{self.events}", "object": "event", "type": kind, "livemode": False}
        payload = json.dumps({**event, "data": {"object": {**obj, **fields}}})
        headers = {"Stripe-Signature": stripe.WebhookSignature.generate_signature_header(payload, SECRET)}
        request = urllib.request.Request(self.webhook_url, payload.encode(), headers)
        with urllib.request.urlopen(request, timeout=10) as response:  # raises unless 2xx
            response.read()
