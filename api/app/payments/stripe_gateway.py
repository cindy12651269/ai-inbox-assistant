"""Stripe in test mode, and the check of its webhook signatures."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import stripe

from app.payments.base import BadWebhook, CheckoutSession, GatewayError, SubscriptionState, WebhookEvent

SIGNATURE_TOLERANCE_S = 300


def _id(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def verify_event(payload: bytes, signature: str | None, secret: str) -> WebhookEvent:
    """The event, if `payload` was signed with `secret` in the last five minutes. No network."""
    try:
        event = stripe.Webhook.construct_event(
            payload, signature, secret, tolerance=SIGNATURE_TOLERANCE_S
        ).to_dict()
        kind, obj = str(event["type"]), event["data"]["object"]
        invoice = kind.startswith("invoice.")
        subscription = obj.get("id") if kind.startswith("customer.subscription.") else obj.get("subscription")
        metadata = obj.get("metadata")
        if invoice:  # the metadata our server set is the subscription's
            details = _subscription_details(obj)
            subscription, metadata = details.get("subscription") or subscription, details.get("metadata")
        return WebhookEvent(
            id=str(event["id"]),
            type=kind,
            livemode=event.get("livemode") is not False,
            org_id=_id((metadata or {}).get("org_id")),
            customer_id=_id(obj.get("customer")),
            subscription_id=_id(subscription),
            invoice_id=_id(obj.get("id")) if invoice else None,
            payment_attempt=int(obj.get("attempt_count") or 0) if invoice else 0,
        )
    except (stripe.SignatureVerificationError, ValueError, KeyError, TypeError, AttributeError):
        raise BadWebhook("not a valid signed event") from None


def _subscription_details(invoice: dict[str, Any]) -> dict[str, Any]:
    """Under `parent` since API version 2025-03-31, at the top before. The webhook endpoint's version,
    which is set at Stripe, decides which one comes."""
    parent = invoice.get("parent") or {}
    return parent.get("subscription_details") or invoice.get("subscription_details") or {}


class StripeGateway:
    def __init__(self, api_key: str, price_id: str, *, http_client: stripe.HTTPClient | None = None) -> None:
        self._client = stripe.StripeClient(api_key, http_client=http_client, max_network_retries=1)
        self._price = price_id

    def _call(self, request: Callable[[], Any]) -> Any:
        try:
            return request()
        except stripe.StripeError as exc:
            raise GatewayError(type(exc).__name__) from None

    def create_customer(self, org_id: str, *, idempotency_key: str) -> str:
        return self._call(
            lambda: self._client.v1.customers.create(
                {"metadata": {"org_id": org_id}}, {"idempotency_key": idempotency_key}
            )
        ).id

    def create_checkout_session(
        self, customer_id: str, org_id: str, *, idempotency_key: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        params = {
            "mode": "subscription",
            "customer": customer_id,
            "client_reference_id": org_id,
            "line_items": [{"price": self._price, "quantity": 1}],
            "metadata": {"org_id": org_id},
            # Subscription events carry the subscription's metadata, not the session's.
            "subscription_data": {"metadata": {"org_id": org_id}},
            "success_url": success_url,
            "cancel_url": cancel_url,
        }
        options = {"idempotency_key": idempotency_key}
        return _session(self._call(lambda: self._client.v1.checkout.sessions.create(params, options)))

    def get_checkout_session(self, session_id: str) -> CheckoutSession:
        return _session(self._call(lambda: self._client.v1.checkout.sessions.retrieve(session_id)))

    def expire_checkout_session(self, session_id: str) -> None:
        self._call(lambda: self._client.v1.checkout.sessions.expire(session_id))

    def create_portal_session(self, customer_id: str, *, return_url: str) -> str:
        params = {"customer": customer_id, "return_url": return_url}
        return self._call(lambda: self._client.v1.billing_portal.sessions.create(params)).url

    def get_subscription(self, subscription_id: str) -> SubscriptionState:
        found = self._call(lambda: self._client.v1.subscriptions.retrieve(subscription_id))
        return SubscriptionState(
            id=found.id, customer_id=found.customer, status=found.status, livemode=found.livemode
        )


def _session(found: Any) -> CheckoutSession:
    data = found.to_dict()
    return CheckoutSession(
        id=data["id"],
        status=data["status"],
        url=data.get("url"),
        subscription_id=_id(data.get("subscription")),
    )
