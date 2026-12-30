"""The form webhook: signature, payload, duplicates, limits, and what a form message may not do."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditLog, Contact, Message, Org
from app.db.org import bind_org
from app.domain import form
from app.domain.memory import MemorySource
from app.services import memory, review
from app.services.intake import take_submission
from tests.factories import NOW, ORG, OTHER_ORG, add_draft
from tests.signin import Keys, client_for
from tests.test_send_layer import REVIEWER

SECRET = "made-up-form-secret-for-tests-only-0000"
ENV = {"GATEWAY_FORM_SECRET": SECRET, "FORM_ORG_ID": ORG}
VECTORS = json.loads((Path(__file__).parents[2] / "testdata" / "form-signature-vectors.json").read_text())
SENDER = "maria.lopez@example.com"


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["name"])
def test_the_shared_signature_vectors(case):
    assert (
        form.verified(
            case["secret"],
            timestamp=case["timestamp"],
            signature=case["signature"],
            body=case["body"].encode(),
            now_s=case["now"],
        )
        is case["valid"]
    )


@pytest.fixture
def site(app_db):
    factory, owner = app_db
    with owner() as s:
        for org in (ORG, OTHER_ORG):
            bind_org(s, org)
            if s.get(Org, org) is None:
                s.add(Org(org_id=org, name=org, created_at=NOW))
            s.commit()
    clock = [NOW]
    client = client_for(factory, Keys(), **ENV)
    from app.api.deps import get_clock

    client.app.dependency_overrides[get_clock] = lambda: lambda: clock[0]
    return client, owner, clock


def payload(form_id="f1", message="Where is my order?", email=SENDER, **extra):
    return {"id": form_id, "email": email, "message": message, **extra}


def post(site, data, *, secret=SECRET, at=None, raw=None):
    client, _, clock = site
    body = raw if raw is not None else json.dumps(data).encode()
    timestamp = str(int((at or clock[0]).timestamp()))
    headers = {"X-Form-Timestamp": timestamp, "X-Form-Signature": form.signed(secret, timestamp, body)}
    return client.post("/intake/form", content=body, headers=headers)


def rows(site, model=Message, org=ORG):
    with site[1]() as s:
        bind_org(s, org)
        return list(s.scalars(select(model).where(model.org_id == org)))


def fetch_rows(site):
    return [r.payload for r in rows(site, AuditLog) if r.action == "mail.fetch"]


def test_a_submission_is_stored_as_a_form_message(site):
    response = post(site, payload(email="Maria.Lopez@Example.com", subject="Order"))
    assert (response.status_code, response.json()) == (200, {"result": "stored"})
    [m] = rows(site)
    assert (m.provider, m.source, m.provider_id, m.sender) == ("form", "form", "f1", SENDER)
    assert rows(site, Contact) == []
    [entry] = fetch_rows(site)
    assert entry["stored"] == 1 and SENDER not in json.dumps(entry) and "order" not in json.dumps(entry)
    assert rows(site, Message, OTHER_ORG) == []


@pytest.mark.parametrize(
    "request_args,status",
    [
        ({"secret": "x" * 40}, 400),
        ({"at": NOW - timedelta(seconds=301)}, 400),
        ({"raw": b"not json"}, 422),
        ({"raw": b"x" * (form.MAX_BODY_BYTES + 1)}, 413),
    ],
)
def test_refused_requests_store_nothing(site, request_args, status):
    assert post(site, payload(), **request_args).status_code == status
    assert rows(site) == []


@pytest.mark.parametrize(
    "data",
    [
        payload(org_id=OTHER_ORG),
        payload(form_id="a b"),
        payload(form_id="x" * 65),
        payload(email="a@example.com, b@example.com"),
        payload(email="a\u0000@example.com"),
        payload(message="   "),
        payload(message="x" * 10_001),
        payload(subject="s" * 201),
        {"id": "f1", "message": "no address"},
    ],
)
def test_bad_payloads(site, data):
    response = post(site, data)
    assert response.status_code == 422 and "example.com" not in response.text
    assert rows(site) == []


def test_the_same_id_is_stored_once_and_other_content_is_a_conflict(site, caplog):
    caplog.set_level(logging.WARNING)
    assert post(site, payload()).json() == {"result": "stored"}
    site[2][0] = NOW + timedelta(days=2)  # however late
    assert post(site, payload()).json() == {"result": "duplicate"}
    response = post(site, payload(message="Something else, private"))
    assert response.status_code == 409 and len(rows(site)) == 1
    assert "id_reused" in caplog.text and SENDER not in caplog.text and "private" not in caplog.text


def test_the_same_content_within_ten_minutes_is_one(site):
    post(site, payload("f1", "Where is  my order?"))
    site[2][0] = NOW + timedelta(minutes=9)
    assert post(site, payload("f2", "Where is my order?\n")).json() == {"result": "duplicate"}
    assert post(site, payload("f3", "where is my order?")).json() == {"result": "stored"}  # case counts
    site[2][0] = NOW + timedelta(minutes=11)
    assert post(site, payload("f4", "Where is my order?")).json() == {"result": "stored"}
    assert len(rows(site)) == 3
    assert [e["duplicates_content"] for e in fetch_rows(site) if "duplicates_content" in e] == [1]


def test_the_sender_limit_answers_retry_after_but_not_to_a_retry(site, caplog):
    caplog.set_level(logging.WARNING)
    for n in range(form.PER_SENDER):
        assert post(site, payload(f"f{n}", f"question {n}")).status_code == 200
    response = post(site, payload("new", "one more"))
    assert response.status_code == 429 and 3590 <= int(response.headers["retry-after"]) <= 3601
    assert "rate_limited" in caplog.text and SENDER not in caplog.text
    assert post(site, payload("f0", "question 0")).json() == {"result": "duplicate"}
    assert post(site, payload("o", "hello", email="other@example.com")).status_code == 200
    site[2][0] = NOW + timedelta(hours=1, seconds=1)
    assert post(site, payload("new", "one more")).status_code == 200


def test_the_org_limit(site):
    for n in range(form.PER_ORG):
        assert post(site, payload(f"f{n}", "q", email=f"p{n}@example.com")).status_code == 200
    assert post(site, payload("new", "q", email="new@example.com")).status_code == 429


def test_an_org_without_its_row_and_an_unset_up_api_get_nothing(app_db, caplog):
    factory, _ = app_db
    body = json.dumps(payload()).encode()
    unset = client_for(factory, Keys())
    assert unset.post("/intake/form", content=body).status_code == 503
    ghost = client_for(factory, Keys(), GATEWAY_FORM_SECRET=SECRET, FORM_ORG_ID="nobody")
    from app.api.deps import get_clock

    ghost.app.dependency_overrides[get_clock] = lambda: lambda: NOW
    assert post((ghost, None, [NOW]), payload()).status_code == 503
    assert "unknown_org" in caplog.text


def test_the_demo_has_no_form_endpoint(app_db):
    client = client_for(app_db[0], Keys(), DEMO_MODE="1", DEMO_SECRET="d" * 40, **ENV)
    assert "/intake/form" not in {getattr(r, "path", "") for r in client.app.routes}


@pytest.mark.parametrize(
    "env",
    [
        {"GATEWAY_FORM_SECRET": SECRET},
        {"FORM_ORG_ID": ORG},
        {"GATEWAY_FORM_SECRET": "short", "FORM_ORG_ID": ORG},
        {"GATEWAY_FORM_SECRET": SECRET, "FORM_ORG_ID": "Not An Org"},
    ],
)
def test_half_set_up_is_a_start_error_that_shows_no_value(env):
    with pytest.raises(ValueError) as caught:
        Settings.from_env(env)
    assert SECRET not in str(caught.value) and "short" != str(caught.value)
    assert SECRET not in repr(Settings.from_env(ENV))


def test_nothing_is_remembered_from_a_form_message(site):
    post(site, payload())
    with site[1]() as s:
        bind_org(s, ORG)
        draft = add_draft(s, contact=False)
        s.get(Message, draft.message_id).source = "form"
        s.commit()
        m = s.get(Message, draft.message_id)
        with pytest.raises(memory.MemoryRefused, match="unverified"):
            memory.create_memory(
                s, org_id=ORG, message_id=m.id, text="note", source=MemorySource.MANUAL, actor="t"
            )
        with pytest.raises(review.InvalidInput, match="unverified"):
            review.edit_and_approve(
                s,
                org_id=ORG,
                draft_id=draft.id,
                reviewer=REVIEWER,
                expected_version=1,
                body="Hi there, we are looking into your order.",
                acknowledged_flags=[],
                remember="likes mornings",
                now=NOW,
            )


def test_parallel_submissions_store_one(app_db):
    """Postgres as inbox_app: the lock, the checks and the insert are one transaction."""
    factory, owner = app_db
    if owner is factory:
        pytest.skip("needs TEST_DATABASE_URL (Postgres)")
    workers = 8

    def race(ids):
        barrier = Barrier(workers)

        def submit(form_id):
            with factory() as s:
                bind_org(s, ORG)
                barrier.wait()
                return take_submission(
                    s, org_id=ORG, form_id=form_id, email=SENDER, subject="", body=f"about {ids[0]}", now=NOW
                ).result

        with ThreadPoolExecutor(workers) as pool:
            return sorted(pool.map(submit, ids))

    for _ in range(3):  # several rounds: one lucky ordering proves nothing
        with owner() as s:
            bind_org(s, ORG)
            s.query(Message).delete()
            s.commit()
        assert race(["same"] * workers) == ["duplicate"] * (workers - 1) + ["stored"]
        assert race([f"different-{n}" for n in range(workers)]) == ["duplicate"] * (workers - 1) + ["stored"]
        with owner() as s:
            bind_org(s, ORG)
            assert len(list(s.scalars(select(Message)))) == 2
