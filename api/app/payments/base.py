"""What billing needs from the payment provider (task 2.3, ADR 0027)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class GatewayError(RuntimeError):
    """The provider did not answer as needed. The message is the error's type only."""


class BadWebhook(ValueError):
    """The request is not a fresh event signed with our secret, or not one that can be read."""


@dataclass(frozen=True)
class CheckoutSession:
    id: str
    status: str  # "open", "complete" or "expired"
    url: str | None
    subscription_id: str | None = None


@dataclass(frozen=True)
class SubscriptionState:
    id: str
    customer_id: str
    status: str
    livemode: bool


@dataclass(frozen=True)
class WebhookEvent:
    id: str
    type: str
    livemode: bool
    org_id: str | None  # from the metadata our server set
    customer_id: str | None
    subscription_id: str | None
    invoice_id: str | None = None  # of an invoice event, like the next
    payment_attempt: int = 0


class PaymentGateway(Protocol):
    def create_customer(self, org_id: str, *, idempotency_key: str) -> str: ...

    def create_checkout_session(
        self, customer_id: str, org_id: str, *, idempotency_key: str, success_url: str, cancel_url: str
    ) -> CheckoutSession: ...

    def get_checkout_session(self, session_id: str) -> CheckoutSession: ...

    def expire_checkout_session(self, session_id: str) -> None: ...

    def create_portal_session(self, customer_id: str, *, return_url: str) -> str: ...

    def get_subscription(self, subscription_id: str) -> SubscriptionState: ...
