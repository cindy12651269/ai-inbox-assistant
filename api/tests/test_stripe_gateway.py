"""The real StripeGateway over a stub HTTP client: what it would send to Stripe (task 2.3)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import stripe

from app.payments.stripe_gateway import StripeGateway


class Recorder(stripe.HTTPClient):
    name = "recorder"

    def __init__(self, answer: dict) -> None:
        super().__init__()
        self.answer, self.sent = answer, []

    def request(self, method, url, headers, post_data=None, **kwargs):
        form = {key: value for key, [value] in parse_qs(post_data or "").items()}
        self.sent.append((method, urlsplit(url).path, dict(headers), form))
        return json.dumps(self.answer), 200, {}


def _gateway(answer: dict) -> tuple[StripeGateway, Recorder]:
    http = Recorder(answer)
    return StripeGateway("sk_test_x", "price_x", http_client=http), http


def test_the_customer_carries_the_org_and_the_key():
    gateway, http = _gateway({"id": "cus_1", "object": "customer"})
    assert gateway.create_customer("acme", idempotency_key="key-1") == "cus_1"
    [(method, path, headers, form)] = http.sent
    assert (method, path) == ("post", "/v1/customers")
    assert headers["Idempotency-Key"] == "key-1"
    assert form == {"metadata[org_id]": "acme"}


def test_the_session_carries_the_org_in_both_places_and_the_key():
    answer = {"id": "cs_1", "object": "checkout.session", "status": "open", "url": "https://pay.test/1"}
    gateway, http = _gateway(answer)
    found = gateway.create_checkout_session(
        "cus_1",
        "acme",
        idempotency_key="key-2",
        success_url="https://app.test/ok",
        cancel_url="https://app.test/no",
    )
    assert (found.id, found.status, found.url) == ("cs_1", "open", "https://pay.test/1")
    [(method, path, headers, form)] = http.sent
    assert (method, path) == ("post", "/v1/checkout/sessions")
    assert headers["Idempotency-Key"] == "key-2"
    assert form["metadata[org_id]"] == form["subscription_data[metadata][org_id]"] == "acme"
    assert (form["customer"], form["line_items[0][price]"], form["mode"]) == (
        "cus_1",
        "price_x",
        "subscription",
    )
