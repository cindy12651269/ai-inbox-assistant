"""Plan, Checkout, Portal and Stripe's webhook (task 2.3, ADR 0027). Test mode only; not mounted
in the public demo.

Any member may read the plan; only an owner is sent to Stripe. The webhook has no user: its
signature is the only thing that lets it in."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.api.deps import ClockDep, Reviewer, ReviewerDep, SessionDep, SettingsDep
from app.config import Settings
from app.domain.billing import can_checkout, has_room, is_pro
from app.payments.base import BadWebhook, GatewayError, PaymentGateway
from app.payments.stripe_gateway import StripeGateway, verify_event
from app.services import billing

MAX_WEBHOOK_BYTES = 256_000
NOT_CONFIGURED = "billing is not configured"
UNREACHABLE = "Stripe could not be reached; try again"

router = APIRouter(prefix="/billing", tags=["billing"])


def _configured(settings: Settings) -> bool:
    return all(
        (
            settings.stripe_secret_key,
            settings.stripe_webhook_secret,
            settings.stripe_price_pro,
            settings.app_base_url,
        )
    )


def get_payments(settings: SettingsDep) -> PaymentGateway | None:
    if not _configured(settings):
        return None
    return StripeGateway(settings.stripe_secret_key, settings.stripe_price_pro)


PaymentsDep = Annotated[PaymentGateway | None, Depends(get_payments)]


class BillingOut(BaseModel):
    plan: str  # "free" or "pro"
    status: str | None  # Stripe's, or null without a subscription
    used: int
    cap: int
    period: str  # the UTC month the count is for
    waiting: int  # at the cap, the messages that wait for room; 0 below it
    configured: bool  # billing is set up on this server
    can_upgrade: bool  # billing is set up and a Checkout may be started
    can_manage: bool  # there is a Stripe customer for the Portal


class RedirectOut(BaseModel):
    url: str


@router.get("", response_model=BillingOut)
def read_plan(
    session: SessionDep,
    reviewer: ReviewerDep,
    settings: SettingsDep,
    clock: ClockDep,
) -> BillingOut:
    plan = billing.current_plan(session, reviewer.org_id, clock())
    at_cap = not has_room(plan.used, plan.cap)
    return BillingOut(
        plan="pro" if is_pro(plan.status) else "free",
        status=plan.status if plan.status != "none" else None,
        used=plan.used,
        cap=plan.cap,
        period=plan.period,
        waiting=billing.waiting_messages(session, reviewer.org_id) if at_cap else 0,
        configured=_configured(settings),
        can_upgrade=_configured(settings) and can_checkout(plan.status),
        can_manage=_configured(settings) and plan.has_customer,
    )


def _owner_and_gateway(reviewer: Reviewer, gateway: PaymentGateway | None) -> PaymentGateway:
    if reviewer.role != "owner":
        raise HTTPException(403, "only an owner may change the plan")
    if gateway is None:
        raise HTTPException(503, NOT_CONFIGURED)
    return gateway


@router.post("/checkout", response_model=RedirectOut)
def checkout(
    session: SessionDep, reviewer: ReviewerDep, settings: SettingsDep, payments: PaymentsDep
) -> RedirectOut:
    """403 not an owner, 409 already subscribed or being confirmed, 502 Stripe, 503 not set up."""
    gateway = _owner_and_gateway(reviewer, payments)
    try:
        url = billing.start_checkout(
            session,
            gateway,
            org_id=reviewer.org_id,
            actor=reviewer.actor,
            price_id=settings.stripe_price_pro,
            base_url=settings.app_base_url.rstrip("/"),
        )
    except billing.Refused as exc:
        raise HTTPException(409, str(exc)) from None
    except GatewayError:
        raise HTTPException(502, UNREACHABLE) from None
    return RedirectOut(url=url)


@router.post("/portal", response_model=RedirectOut)
def portal(
    session: SessionDep,
    reviewer: ReviewerDep,
    settings: SettingsDep,
    payments: PaymentsDep,
) -> RedirectOut:
    gateway = _owner_and_gateway(reviewer, payments)
    customer = billing.customer_of(session, reviewer.org_id)
    session.rollback()  # no transaction while Stripe is called
    if customer is None:
        raise HTTPException(409, "there is no billing account yet")
    try:
        url = gateway.create_portal_session(
            customer, return_url=f"{settings.app_base_url.rstrip('/')}/billing"
        )
    except GatewayError:
        raise HTTPException(502, UNREACHABLE) from None
    return RedirectOut(url=url)


async def _read_capped(request: Request) -> bytes:
    body = bytearray()
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "too large")
    return bytes(body)


@router.post("/webhook")
async def webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    payments: PaymentsDep,
    clock: ClockDep,
) -> dict[str, str]:
    """400 not a signed test-mode event, 413 too large, 502 Stripe, 503 not set up. Anything but
    200 makes Stripe send it again."""
    if payments is None:
        raise HTTPException(503, NOT_CONFIGURED)
    payload = await _read_capped(request)
    try:
        event = verify_event(payload, request.headers.get("stripe-signature"), settings.stripe_webhook_secret)
    except BadWebhook as exc:
        raise HTTPException(400, str(exc)) from None
    if event.livemode:
        raise HTTPException(400, "only test-mode events are accepted")
    try:
        result = await run_in_threadpool(billing.handle_event, session, payments, event, clock)
    except GatewayError:
        raise HTTPException(502, UNREACHABLE) from None
    return {"result": result}
