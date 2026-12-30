"""Through the webhook gateway to the real API (task 2.16, ADR 0031): a signed Stripe event is
accepted there, a forged one never arrives. Both listen on loopback; Stripe is a stand-in.

Needs `npm run build` in gateway/. Skipped without it, unless REQUIRE_GATEWAY=1 (CI's gateway job).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
import stripe
import uvicorn
from sqlalchemy import select

from app.api.billing import get_payments
from app.db.models import Member, StripeEvent
from app.db.org import bind_org
from tests.factories import ORG
from tests.signin import ANA, Keys, add_test_members, bearer, client_for
from tests.test_billing_api import ENV, SECRET, Gateway

SERVER = Path(__file__).parents[2] / "gateway" / "dist" / "server.js"
LOOPBACK = "127.0.0.1"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """In place of the suite's rule of no connections at all: this test needs loopback ones."""
    real = socket.socket.connect

    def loopback_only(self, address):
        if address[0] != LOOPBACK:
            raise RuntimeError("network access in tests is not allowed")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)


def _built() -> str:
    node = shutil.which("node")
    if node and SERVER.exists():
        return node
    if os.environ.get("REQUIRE_GATEWAY") == "1":
        pytest.fail("the gateway is not built, or node is missing")
    pytest.skip("the gateway is not built (cd gateway && npm ci && npm run build)")


def _wait(ready, what: str) -> None:
    deadline = time.monotonic() + 15
    while not ready():
        if time.monotonic() > deadline:
            pytest.fail(f"{what} did not start")
        time.sleep(0.05)


def test_a_signed_event_passes_and_a_forged_one_never_arrives(app_db):
    node = _built()
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    with owner() as s:
        bind_org(s, ORG)
        s.get(Member, ANA).role = "owner"
        s.commit()
    client = client_for(factory, Keys(), **ENV)
    payments = Gateway()
    client.app.dependency_overrides[get_payments] = lambda: payments
    assert client.post("/billing/checkout", headers=bearer()).status_code == 200
    payments.subscriptions["sub_1"] = "active"

    arrived: list[str] = []

    async def counted(scope, receive, send):
        if scope["type"] == "http":
            arrived.append(scope["path"])
        await client.app(scope, receive, send)

    listener = socket.socket()
    listener.bind((LOOPBACK, 0))
    api = uvicorn.Server(uvicorn.Config(counted, lifespan="off", log_level="warning"))
    serving = threading.Thread(target=api.run, kwargs={"sockets": [listener]}, daemon=True)
    serving.start()
    front = None
    try:
        _wait(lambda: api.started, "the API")
        front = subprocess.Popen(
            [node, str(SERVER)],
            env={
                "PATH": os.environ["PATH"],
                "GATEWAY_UPSTREAM_URL": f"http://{LOOPBACK}:{listener.getsockname()[1]}",
                "GATEWAY_PORT": "0",
                "STRIPE_WEBHOOK_SECRET": SECRET,
            },
            stdout=subprocess.PIPE,
            text=True,
        )
        url = f"http://{LOOPBACK}:{json.loads(front.stdout.readline())['port']}/webhooks/stripe"

        obj = {"id": "sub_1", "customer": "cus_1", "metadata": {"org_id": ORG}, "note": "訂單 é"}
        event = {"id": "evt_1", "object": "event", "type": "customer.subscription.updated"}
        payload = json.dumps({**event, "livemode": False, "data": {"object": obj}}, ensure_ascii=False)

        def post(secret: str) -> httpx.Response:
            header = stripe.WebhookSignature.generate_signature_header(payload, secret)
            headers = {"Stripe-Signature": header, "Content-Type": "application/json"}
            return httpx.post(url, content=payload.encode(), headers=headers, trust_env=False)

        assert post("whsec_forged").status_code == 400
        assert arrived == []

        accepted = post(SECRET)
        assert (accepted.status_code, accepted.json()) == (200, {"result": "applied"})
        assert arrived == ["/billing/webhook"]
        with factory() as s:
            bind_org(s, ORG)
            assert [e.event_id for e in s.scalars(select(StripeEvent))] == ["evt_1"]
    finally:
        if front is not None:
            front.terminate()
            front.wait(timeout=20)
        api.should_exit = True
        serving.join(timeout=10)
        listener.close()
