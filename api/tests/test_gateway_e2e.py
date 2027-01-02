"""Through the webhook gateway to the real API (task 2.16, ADR 0031): a signed Stripe event is
accepted there, a forged one never arrives. A signed web form (task 2.7) is stored, and a signed tool
call of the voice agent (task 3.1) is answered. Both listen on loopback; Stripe is a stand-in.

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
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import stripe
import uvicorn
from sqlalchemy import select

from app.api.billing import get_payments
from app.api.deps import get_clock, get_knowledge_base
from app.db.models import Member, Message, StripeEvent, Task
from app.db.org import bind_org
from app.domain import form
from tests.factories import ORG
from tests.signin import ANA, Keys, add_test_members, bearer, client_for
from tests.test_billing_api import ENV, SECRET, Gateway

SERVER = Path(__file__).parents[2] / "gateway" / "dist" / "server.js"
LOOPBACK = "127.0.0.1"
FORM_SECRET = "made-up-form-secret-for-tests-only-0000"
VAPI_SECRET = "made-up-voice-secret-for-tests-only-0000"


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


@contextmanager
def _behind_the_gateway(app, env: dict[str, str]):
    """The API and the built gateway in front of it, both on loopback: (gateway URL, the paths
    that reached the API)."""
    node = _built()
    arrived: list[str] = []

    async def counted(scope, receive, send):
        if scope["type"] == "http":
            arrived.append(scope["path"])
        await app(scope, receive, send)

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
                **env,
            },
            stdout=subprocess.PIPE,
            text=True,
        )
        yield f"http://{LOOPBACK}:{json.loads(front.stdout.readline())['port']}", arrived
    finally:
        if front is not None:
            front.terminate()
            front.wait(timeout=20)
        api.should_exit = True
        serving.join(timeout=10)
        listener.close()


def test_a_signed_event_passes_and_a_forged_one_never_arrives(app_db):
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

    with _behind_the_gateway(client.app, {"STRIPE_WEBHOOK_SECRET": SECRET}) as (base, arrived):
        url = f"{base}/webhooks/stripe"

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


def test_a_signed_form_passes_and_is_stored(app_db):
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    client = client_for(factory, Keys(), GATEWAY_FORM_SECRET=FORM_SECRET, FORM_ORG_ID=ORG)
    client.app.dependency_overrides[get_clock] = lambda: lambda: datetime.now(UTC)
    env = {"GATEWAY_FORM_SECRET": FORM_SECRET, "GATEWAY_FORM_UPSTREAM_PATH": "/intake/form"}
    payload = json.dumps(
        {"id": "f1", "email": "maria.lopez@example.com", "message": "訂單 é"}, ensure_ascii=False
    ).encode()
    with _behind_the_gateway(client.app, env) as (base, arrived):

        def post(secret: str) -> httpx.Response:
            timestamp = str(int(time.time()))
            headers = {
                "X-Form-Timestamp": timestamp,
                "X-Form-Signature": form.signed(secret, timestamp, payload),
                "Content-Type": "application/json",
            }
            return httpx.post(f"{base}/webhooks/form", content=payload, headers=headers, trust_env=False)

        assert post("x" * 40).status_code == 400
        assert arrived == []
        accepted = post(FORM_SECRET)
        assert (accepted.status_code, accepted.json()) == (200, {"result": "stored"})
        assert arrived == ["/intake/form"]
    with owner() as s:
        bind_org(s, ORG)
        assert [m.body for m in s.scalars(select(Message))] == ["訂單 é"]


def test_a_signed_tool_call_passes_and_makes_a_task(app_db):
    factory, owner = app_db
    add_test_members(owner.kw["bind"])
    client = client_for(factory, Keys(), GATEWAY_VAPI_SECRET=VAPI_SECRET, VOICE_ORG_ID=ORG)
    client.app.dependency_overrides[get_clock] = lambda: lambda: datetime.now(UTC)
    client.app.dependency_overrides[get_knowledge_base] = lambda: None
    env = {"GATEWAY_VAPI_SECRET": VAPI_SECRET, "GATEWAY_VAPI_UPSTREAM_PATH": "/voice/vapi"}
    call = {"id": "t1", "type": "function", "function": {"name": "create_task", "arguments": {"title": "é"}}}
    message = {"type": "tool-calls", "call": {"id": "c1"}, "toolCallList": [call]}
    payload = json.dumps({"message": message}, ensure_ascii=False).encode()
    with _behind_the_gateway(client.app, env) as (base, arrived):

        def post(secret: str) -> httpx.Response:
            timestamp = str(int(time.time() * 1000))
            headers = {
                "X-Timestamp": timestamp,
                "X-Signature": form.signed(secret, timestamp, payload),
                "Content-Type": "application/json",
            }
            return httpx.post(f"{base}/webhooks/vapi", content=payload, headers=headers, trust_env=False)

        assert post("x" * 40).status_code == 400
        assert arrived == []
        accepted = post(VAPI_SECRET)
        assert accepted.status_code == 200 and "result" in accepted.json()["results"][0]
        assert arrived == ["/voice/vapi"]
    with owner() as s:
        bind_org(s, ORG)
        assert len(list(s.scalars(select(Task)))) == 1
