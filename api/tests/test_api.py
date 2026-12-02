import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.domain.drafts import Draft  # noqa: E402
from app.main import _DRAFTS, app  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def seed():
    _DRAFTS.clear()
    _DRAFTS["d1"] = Draft(id="d1", message_id="m1", body="Hello")
    yield
    _DRAFTS.clear()


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_approve():
    r = client.post("/drafts/d1/review", json={"action": "approve", "actor": "cindy"})
    assert r.status_code == 200 and r.json()["status"] == "approved"


def test_send_not_allowed_via_review():
    r = client.post("/drafts/d1/review", json={"action": "send", "actor": "cindy"})
    assert r.status_code == 400


def test_invalid_transition_conflict():
    client.post("/drafts/d1/review", json={"action": "reject", "actor": "cindy"})
    r = client.post("/drafts/d1/review", json={"action": "approve", "actor": "cindy"})
    assert r.status_code == 409


def test_unknown_draft():
    assert client.post("/drafts/nope/review", json={"action": "approve", "actor": "c"}).status_code == 404
