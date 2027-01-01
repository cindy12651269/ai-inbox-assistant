"""POST /contacts/import/* (task 2.8, ADR 0036). On Postgres the app is under row level security (the
`app_db` fixture). Synthetic data only."""

from __future__ import annotations

import json
import logging
from datetime import date

import pytest
from sqlalchemy import select

from app.api import deps
from app.db.models import AuditLog, Contact
from app.db.org import bind_org
from app.domain import contact_import as rules
from app.domain.audit_view import details
from app.services import contact_import as service
from app.services import orgs
from tests.factories import NOW, add_contact
from tests.signin import ANA, BEN, NOBODY, Keys, bearer, client_for
from tests.test_contact_import import SAMPLE
from tests.test_kb_api import call_raw

CAROL = NOBODY  # here a reviewer of acme
MARKER = "zebracrossing"
FILE = (
    b"email,name,phone,email consent,sms consent,opt out,notes\n"
    b"ana@example.com,Ana,+1 415 555 0101,yes,yes,,x\n"
    b"ben@example.com,Ben,,no,,,\n"
    b"carla@example.com,,,yes,,yes,\n"
    b"zebracrossing,Dai,,no,,,\n"
)
COLUMNS = {
    **{"email": 0, "name": 1, "phone": 2, "consent_email": 3, "consent_sms": 4, "opt_out": 5},
}


@pytest.fixture
def world(app_db):
    """(client, the owner's session factory). Ana owns acme, Carol reviews for it, Ben owns globex."""
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="Acme", user_id=ANA, role="owner")
        orgs.add_member(s, org_id="acme", name="Acme", user_id=CAROL, role="reviewer")
        orgs.add_member(s, org_id="globex", name="Globex", user_id=BEN, role="owner")
    client = client_for(app, Keys())
    client.app.dependency_overrides[deps.get_clock] = lambda: lambda: NOW
    return client, owner


def post(client, path="", content=FILE, user=ANA, columns=None, zone="Asia/Taipei", digest="", **params):
    params = {"column": [f"{k}:{v}" for k, v in (columns or COLUMNS).items()], "timezone": zone, **params}
    headers = {**bearer(user), "X-Import-Digest": digest}
    return client.post(f"/contacts/import{path}", content=content, params=params, headers=headers)


def preview(client, **kwargs) -> dict:
    response = post(client, "/preview", **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def run(client, digest, **kwargs):
    return post(client, digest=digest, **{"confirmed": rules.CONSENT_STATEMENT, **kwargs})


def contacts(owner, org="acme") -> dict[str, Contact]:
    with owner() as s:
        bind_org(s, org)
        return {c.email: c for c in s.scalars(select(Contact).where(Contact.org_id == org))}


def rows(owner, action=None, org="acme") -> list[AuditLog]:
    with owner() as s:
        bind_org(s, org)
        query = select(AuditLog).where(AuditLog.org_id == org).order_by(AuditLog.created_at)
        return list(s.scalars(query.where(AuditLog.action == action) if action else query))


def seed(owner, **fields) -> None:
    with owner() as s:
        bind_org(s, fields.get("org_id", "acme"))
        add_contact(s, **fields)


def test_columns_preview_import(world):
    client, owner = world
    seed(owner, email="ben@example.com", consents=("email",), timezone="Europe/Paris")
    before = len(rows(owner))

    read = client.post("/contacts/import/columns", content=FILE, headers=bearer()).json()
    assert read["mapping"] == COLUMNS and read["columns"][6] == "notes" and read["rows"] == 4
    assert "Asia/Taipei" in read["timezones"] and "localtime" not in read["timezones"]

    shown = preview(client)
    counts = shown["counts"]
    assert (counts["new"], counts["updated"], counts["unchanged"], counts["invalid"]) == (2, 1, 0, 1)
    assert (counts["gain_consent"], counts["lose_consent"], counts["newly_opted_out"]) == (1, 1, 1)
    assert counts["yes_ignored"] == 1 and shown["ignored_columns"] == [6]
    assert shown["rows"][0] == {
        **{"row": 2, "outcome": "new", "email": "ana@example.com", "name": "Ana", "phone": "+14155550101"},
        **{"last_interaction_on": None, "timezone": "Asia/Taipei", "consents": ["email", "sms"]},
        **{"opted_out": False, "gained": ["email", "sms"], "lost": [], "revoked": []},
    }
    assert shown["errors"] == [
        {"row": 5, "column": 0, "reason": "bad_email", "asks_to_stop": True, "suggestion": None}
    ]
    assert set(contacts(owner)) == {"ben@example.com"} and len(rows(owner)) == before  # nothing written

    done = run(client, shown["digest"])
    assert done.status_code == 200 and done.json()["counts"] == counts
    stored = contacts(owner)
    assert set(stored) == {"ana@example.com", "ben@example.com", "carla@example.com"}
    ana, ben, carla = (stored[f"{n}@example.com"] for n in ("ana", "ben", "carla"))
    assert (ana.name, ana.phone, ana.consents, ana.opted_out) == (
        "Ana",
        "+14155550101",
        ["email", "sms"],
        False,
    )
    assert (ben.name, ben.consents, ben.timezone) == ("Ben", [], "Europe/Paris")
    assert (carla.consents, carla.opted_out, carla.timezone) == ([], True, "Asia/Taipei")


def test_the_audit_rows_say_who_confirmed_and_hold_no_value(world):
    client, owner = world
    seed(owner, email="ben@example.com")
    import_id = run(client, preview(client)["digest"]).json()["import_id"]

    [summary] = rows(owner, "contact.import")
    assert summary.actor == f"reviewer:{ANA}" and summary.entity == f"contact_import:{import_id}"
    assert summary.payload["consent_statement"] == "import-v1"
    assert details("contact.import", summary.payload) == {
        **{"created": 2, "updated": 1, "unchanged": 0, "invalid": 1, "kept_opted_out": 0},
        "yes_revoked": 0,
    }
    changed = rows(owner, "contact.create") + rows(owner, "contact.update")
    ids = {str(c.id) for c in contacts(owner).values()}
    assert {r.payload["contact_id"] for r in changed} == ids and len(changed) == 3
    assert {r.payload["import_id"] for r in changed} == {import_id}
    [update] = rows(owner, "contact.update")
    assert update.payload["fields"] == ["name", "consents", "revoked"] and update.payload["consents"] == []
    assert details("contact.update", update.payload) == {}

    written = json.dumps([[r.actor, r.entity, r.payload] for r in rows(owner)])
    for value in ("example.com", "Ana", "0101", MARKER, "Asia/Taipei", "notes"):
        assert value not in written, value


def test_a_second_click_writes_nothing_and_a_new_preview_says_so(world):
    client, owner = world
    digest = preview(client)["digest"]
    assert run(client, digest).status_code == 200
    written = len(rows(owner))
    again = run(client, digest)
    assert (again.status_code, again.json()["detail"]["reason"]) == (409, "changed")
    shown = preview(client)
    assert (shown["counts"]["new"], shown["counts"]["updated"], shown["counts"]["unchanged"]) == (0, 0, 3)
    nothing = run(client, shown["digest"])
    assert (nothing.status_code, nothing.json()["detail"]["reason"]) == (422, "nothing_to_import")
    assert [r.action for r in rows(owner)[written:]] == ["contact.import_refused"] * 2


@pytest.mark.parametrize("what", ["file", "columns", "zone", "contact", "no digest"])
def test_an_import_that_differs_from_the_preview_is_refused(world, what):
    client, owner = world
    seed(owner, email="ben@example.com")
    digest = preview(client)["digest"]
    changed = {}
    if what == "file":
        changed = {"content": FILE.replace(b"Ana", b"Eva")}
    elif what == "columns":
        changed = {"columns": {k: v for k, v in COLUMNS.items() if k != "name"}}
    elif what == "zone":
        changed = {"zone": "UTC"}
    elif what == "contact":
        seed(owner, email="ben@example.com", opted_out=True)
    else:
        digest = ""
    before = {e: c.updated_at for e, c in contacts(owner).items()}
    response = run(client, digest, **changed)
    assert (response.status_code, response.json()["detail"]["reason"]) == (409, "changed")
    assert {e: c.updated_at for e, c in contacts(owner).items()} == before
    assert rows(owner, "contact.import") == []


def test_it_needs_the_confirmation(world):
    client, owner = world
    digest = preview(client)["digest"]
    for confirmed in ("", "true", "import-v0"):
        response = run(client, digest, confirmed=confirmed)
        assert (response.status_code, response.json()["detail"]["reason"]) == (422, "not_confirmed")
    assert contacts(owner) == {}


def test_only_an_owner_may_use_it_and_no_one_elses_body_is_read(world):
    client, owner = world
    query = b"column=email:0&timezone=UTC"
    for path in ("/contacts/import/columns", "/contacts/import/preview", "/contacts/import"):
        where = {"path": path, "query": query}
        assert call_raw(client.app, {}, 10, **where) == (401, 0)
        assert call_raw(client.app, bearer(CAROL), 10, **where) == (403, 0)
        declared = {**bearer(), "Content-Length": str(rules.MAX_FILE_BYTES + 1)}
        assert call_raw(client.app, declared, 10, **where) == (413, 0)
        status, asked = call_raw(client.app, bearer(), 1000, **where)
        assert (status, asked) == (413, rules.MAX_FILE_BYTES // 65_536 + 1)
    assert contacts(owner) == {}
    # Only the import itself records its refusals.
    reasons = [r.payload["reason"] for r in rows(owner, "contact.import_refused")]
    assert reasons == ["not_owner", "too_large", "too_large"]


@pytest.mark.parametrize(
    ("content", "status", "reason"),
    [
        (MARKER.encode() + b",\xff\xfe", 422, "not_utf8"),
        (f"email\n{MARKER}\x00".encode(), 422, "nul_byte"),
        (f'email\n"{MARKER}'.encode(), 422, "bad_quotes"),
        (f"{MARKER}@example.com\n".encode(), 422, "no_header"),
        (b"email,a,b,c,d,e,f\n", 422, "no_rows"),
        (b"email\n" + MARKER.encode() * 50_000, 413, "too_large"),
    ],
)
def test_a_refused_file_is_not_quoted_anywhere(world, caplog, content, status, reason):
    client, owner = world
    caplog.set_level(logging.DEBUG)
    answers = [client.post("/contacts/import/columns", content=content, headers=bearer())]
    answers += [post(client, "/preview", content=content), run(client, "", content=content)]
    for response in answers:
        assert (response.status_code, response.json()["detail"]["reason"]) == (status, reason)
        assert MARKER not in response.text
    [row] = rows(owner, "contact.import_refused")
    assert set(row.payload) == {"org_id", "reason", "size_bytes"} and row.payload["reason"] == reason
    assert MARKER not in caplog.text


@pytest.mark.parametrize(
    "choice",
    [
        {"zone": "asia/taipei"},
        {"zone": ""},
        {"zone": "localtime"},
        {"columns": {"name": 1}},
        {"columns": {"email": 0, "name": 0}},
        {"columns": {"email": 9}},
        {"columns": {"email": 0, "salary": 1}},
        {"column": ["email:0", "email:1"]},
        {"column": ["email=0"]},
    ],
)
def test_a_choice_that_cannot_be_used(world, choice):
    client, owner = world
    assert post(client, "/preview", **choice).status_code == 422
    assert run(client, "", **choice).status_code == 422
    assert contacts(owner) == {}


def test_a_wrong_case_zone_in_the_file_is_reported_with_the_right_name(world):
    client, _ = world
    content = b"email,timezone\nana@example.com,asia/taipei\n"
    [error] = preview(client, content=content, columns={"email": 0, "timezone": 1})["errors"]
    assert (error["reason"], error["suggestion"]) == ("bad_timezone", "Asia/Taipei")


def test_another_orgs_contacts_are_neither_seen_nor_changed(world):
    client, owner = world
    seed(owner, email="ana@example.com", opted_out=True)
    shown = preview(client, user=BEN)
    assert shown["counts"]["new"] == 3 and shown["counts"]["kept_opted_out"] == 0
    assert run(client, shown["digest"], user=BEN).status_code == 200
    assert set(contacts(owner)) == {"ana@example.com"}
    assert contacts(owner)["ana@example.com"].name is None
    assert contacts(owner, "globex")["ana@example.com"].name == "Ana"


@pytest.mark.parametrize("problem", ["duplicate", "check"])
def test_a_database_error_carries_no_value(world, monkeypatch, caplog, problem):
    """Postgres can put the whole row into the text of a violation, which `hide_parameters` keeps."""
    client, owner = world
    caplog.set_level(logging.DEBUG)
    digest = preview(client)["digest"]
    real = service._write

    def write(session, org_id, changes, ids, now):
        if problem == "duplicate":
            session.add(Contact(org_id=org_id, email="ana@example.com"))
            session.flush()
        else:
            for c in changes:
                object.__setattr__(c.after, "phone", "0912345678")
        real(session, org_id, changes, ids, now)

    monkeypatch.setattr(service, "_write", write)
    response = run(client, digest)
    expected = (409, "changed") if problem == "duplicate" else (500, "failed")
    assert (response.status_code, response.json()["detail"]["reason"]) == expected
    everything = response.text + caplog.text + json.dumps([r.payload for r in rows(owner)])
    for value in ("ana@example.com", "0912345678", "Ana"):
        assert value not in everything
    assert contacts(owner) == {}


def test_the_sample_file_imports(world):
    client, owner = world
    content = SAMPLE.read_bytes()
    columns = client.post("/contacts/import/columns", content=content, headers=bearer()).json()["mapping"]
    assert len(columns) == len(rules.FIELDS)
    shown = preview(client, content=content, columns=columns)
    assert run(client, shown["digest"], content=content, columns=columns).status_code == 200
    stored = contacts(owner)
    assert stored["ben.otieno@example.com"].last_interaction_on == date(2026, 10, 21)
    assert stored["carla.rossi@example.com"].name == "=Carla Rossi"
    assert stored["dai.nguyen@example.com"].opted_out and stored["dai.nguyen@example.com"].consents == []


def test_a_revocation_outlives_the_next_file(world):
    client, owner = world
    no = b"email,email consent\nana@example.com,no\n"
    yes = no.replace(b"no", b"yes")
    two = {"email": 0, "consent_email": 1}
    run(client, preview(client, content=no, columns=two)["digest"], content=no, columns=two)
    assert contacts(owner)["ana@example.com"].revoked == ["email"]
    assert rows(owner, "contact.create")[0].payload["revoked"] == ["email"]

    shown = preview(client, content=yes, columns=two)
    assert shown["counts"]["yes_revoked"] == 1 and shown["counts"]["unchanged"] == 1
    assert shown["rows"][0]["revoked"] == ["email"] and shown["rows"][0]["consents"] == []
    assert run(client, shown["digest"], content=yes, columns=two).status_code == 422
    assert contacts(owner)["ana@example.com"].consents == []


def test_a_revocation_since_the_preview_ends_the_import(world):
    client, owner = world
    seed(owner, email="ana@example.com", consents=())
    content, two = b"email,email consent\nana@example.com,yes\n", {"email": 0, "consent_email": 1}
    digest = preview(client, content=content, columns=two)["digest"]
    with owner() as s:
        bind_org(s, "acme")
        s.scalar(select(Contact)).revoked = ["email"]
        s.commit()
    assert run(client, digest, content=content, columns=two).status_code == 409
    assert contacts(owner)["ana@example.com"].consents == []
