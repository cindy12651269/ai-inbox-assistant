"""Pausing the org or a contact, and opting a contact out (task 2.11, ADR 0039).

On Postgres the app connects as inbox_app, under row level security. Synthetic data only."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.config import Settings
from app.db.models import Contact, DraftRecord, OrgAutomation
from app.db.org import bind_org
from app.domain.audit_view import details
from app.domain.consent import Channel, Decision, pause_of
from app.domain.consent import Contact as Person
from app.domain.send_queue import EXPIRY
from app.main import create_app
from app.send import service as send
from app.send.dispatch import LOOK_EVERY_S
from app.services import automation as service
from app.services import orgs
from app.services.contacts import upsert_contact
from tests.factories import NOW, ORG, OTHER_ORG, SENDER, add_contact, add_draft, audit_rows, reload
from tests.signin import ANA, BEN, NOBODY, Keys, bearer, client_for
from tests.test_send_layer import approved, do_send
from tests.test_send_queue import MORNING, REVIEWER, Box
from tests.test_worker import Run, _seed, _statuses

CAROL = NOBODY  # here a reviewer of acme
HOUR = timedelta(hours=1)


@pytest.fixture
def box(app_db):
    return Box(*app_db)


def pause_org(box, paused=True):
    with box.session() as s:
        version = service.org_pause(s, ORG).version
        service.set_org_pause(
            s, org_id=ORG, paused=paused, expected_version=version, actor=REVIEWER, now=box.now
        )


def message_of(box, draft_id) -> uuid.UUID:
    return box.get(draft_id).message_id


def pause_contact(box, draft_id, paused=True):
    with box.session() as s:
        service.set_contact_pause(
            s, org_id=ORG, message_id=message_of(box, draft_id), paused=paused, actor=REVIEWER, now=box.now
        )


def opt_out(box, draft_id) -> bool:
    message_id = message_of(box, draft_id)
    with box.session() as s:
        return service.opt_out(s, org_id=ORG, message_id=message_id, actor=REVIEWER, now=box.now)


STOPS = {
    "org_paused": lambda box, draft_id, paused=True: pause_org(box, paused),
    "contact_paused": pause_contact,
}


# --- the rule -------------------------------------------------------------------------------


def test_a_pause_comes_before_every_other_rule_and_has_no_end_of_its_own():
    person = Person(id="1", consents=frozenset({Channel.EMAIL}))
    held = Person(id="1", opted_out=True, paused=True)
    assert pause_of(False, person) is None and pause_of(False, None) is None
    assert pause_of(True, None) == pause_of(True, held) == Decision(False, "org_paused", None)
    assert pause_of(False, held) == Decision(False, "contact_paused", None)


# --- a press of Send ------------------------------------------------------------------------


@pytest.mark.parametrize("hour", [10, 22], ids=["day", "quiet hours"])
@pytest.mark.parametrize("stop", STOPS)
def test_send_while_paused_sends_and_queues_nothing_and_is_audited(box, stop, hour):
    draft_id = box.draft()
    box.now = NOW.replace(hour=hour)
    STOPS[stop](box, draft_id)
    result = box.press(draft_id)
    assert (result.outcome, result.reason, result.retry_at) == ("paused", stop, None)
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    draft = box.get(draft_id)
    assert (draft.status, draft.send_attempts) == ("approved", 0)
    [row] = box.rows("send.blocked")
    assert (row.actor, row.payload["reason"]) == (REVIEWER, stop)
    assert SENDER not in str(row.payload)
    box.now = NOW
    STOPS[stop](box, draft_id, False)
    assert box.press(draft_id).outcome == "sent"


def test_a_contact_pause_stops_only_that_contact(box):
    stopped, other = box.draft(), box.draft(sender="other@example.com")
    box.now = NOW
    pause_contact(box, stopped)
    assert box.press(stopped).outcome == "paused" and box.press(other).outcome == "sent"


def test_triage_and_drafting_go_on_while_paused(box):
    box.now = NOW
    pause_org(box)
    _seed(box.owner, 1, 2)
    run = Run(box.app, org=ORG, dispatch=box.dispatcher().tick)
    run.steps(3)
    assert set(_statuses(box.owner).values()) == {"drafted"} and box.mailbox.sent == []


# --- what was queued before -----------------------------------------------------------------


@pytest.mark.parametrize("stop", STOPS)
def test_queued_sends_wait_while_paused_without_a_row_per_tick_and_leave_after(box, stop):
    draft_id = box.queued()
    before = box.get(draft_id)
    STOPS[stop](box, draft_id)
    box.now = MORNING
    dispatcher = box.dispatcher()
    written = len(box.rows(None))
    assert [dispatcher.tick() for _ in range(5)] == [LOOK_EVERY_S] * 5
    assert len(box.rows(None)) == written and box.lines == []
    after = box.get(draft_id)
    assert box.mailbox.sent == [] and box.mailbox.lookups == []
    assert (after.send_request_id, after.send_expires_at) == (before.send_request_id, before.send_expires_at)

    box.now = MORNING + HOUR
    STOPS[stop](box, draft_id, False)
    dispatcher.tick()
    assert box.get(draft_id).status == "sent"


@pytest.mark.parametrize("stop", STOPS)
def test_a_pause_never_extends_the_expiry(box, stop):
    draft_id = box.queued()
    STOPS[stop](box, draft_id)
    box.now = MORNING + EXPIRY
    dispatcher = box.dispatcher()
    dispatcher.tick(), dispatcher.tick()
    [row] = box.rows("send.expired")
    assert row.payload["reason"] == "expired" and not box.is_queued(draft_id)
    STOPS[stop](box, draft_id, False)
    dispatcher.tick()
    assert box.mailbox.sent == [] and box.get(draft_id).status == "approved"


def test_after_a_resume_every_check_runs_again(box):
    box.queued()
    pause_org(box)
    box.set(update(Contact).values(consents=[]))
    box.now = MORNING
    pause_org(box, False)
    box.dispatcher().tick()
    [row] = box.rows("send.blocked")
    assert row.payload["reason"] == "no_consent_email" and box.mailbox.sent == []


def test_a_contact_pause_does_not_hold_the_rest_of_the_queue(box):
    stopped, other = box.queued(), box.queued(sender="other@example.com")
    pause_contact(box, stopped)
    box.now = MORNING
    box.dispatcher().tick()
    assert box.get(other).status == "sent" and box.is_queued(stopped)


@pytest.mark.parametrize("stop", STOPS)
def test_a_press_while_paused_leaves_an_earlier_request_as_it_was(box, stop):
    draft_id = box.queued()
    request_id = box.get(draft_id).send_request_id
    STOPS[stop](box, draft_id)
    assert box.press(draft_id).outcome == "paused"
    assert box.get(draft_id).send_request_id == request_id


@pytest.mark.parametrize("stop", STOPS)
def test_a_pause_right_after_the_dispatcher_chose_a_draft_keeps_it_queued(box, monkeypatch, stop):
    draft_id = box.queued()
    box.now = MORNING
    original, done = send.load_message, []

    def paused_first(session, draft):
        if not done:
            done.append(1)
            session.commit()
            STOPS[stop](box, draft_id)
        return original(session, draft)

    monkeypatch.setattr(send, "load_message", paused_first)
    dispatcher = box.dispatcher()
    dispatcher.tick(), dispatcher.tick()
    assert box.mailbox.sent == [] and box.is_queued(draft_id)
    assert box.rows("send.blocked") == box.rows("send.claim") == []


# --- between the claim and the provider call ------------------------------------------------


def _between(box, monkeypatch, change):
    """Run `change` in sessions of its own once the claim is committed."""
    original = send._still_permitted

    def changed_first(session, *args):
        session.commit()
        change()
        return original(session, *args)

    monkeypatch.setattr(send, "_still_permitted", changed_first)


@pytest.mark.parametrize("by", ["press", "worker"])
@pytest.mark.parametrize("stop", [*STOPS, "opted_out"])
def test_a_stop_from_another_session_after_the_claim_is_seen(box, monkeypatch, stop, by):
    draft_id = box.draft() if by == "press" else box.queued()
    act = STOPS.get(stop, opt_out)
    _between(box, monkeypatch, lambda: act(box, draft_id))
    if by == "press":
        box.now = NOW
        result = box.press(draft_id)
        assert (result.outcome, result.reason) == ("blocked" if stop == "opted_out" else "paused", stop)
    else:
        box.now = MORNING
        box.dispatcher().tick()
    draft = box.get(draft_id)
    word = "consent_revoked" if stop == "opted_out" else "paused"
    assert (draft.status, draft.send_error) == ("send_failed", f"{word}: {stop}")
    assert box.mailbox.sent == [] and not box.is_queued(draft_id)
    [row] = box.rows("send.blocked")
    assert (row.payload["stage"], row.payload["reason"]) == ("after_claim", stop)


@pytest.mark.parametrize("calls_that_work", [0, 1], ids=["before the claim", "after the claim"])
def test_if_the_pause_cannot_be_read_nothing_is_sent(box, monkeypatch, calls_that_work):
    draft_id = box.draft()
    box.now, original, calls = NOW, send.org_pause, []

    def unreadable(*args):
        calls.append(1)
        if len(calls) > calls_that_work:
            raise ConnectionError("no answer")
        return original(*args)

    monkeypatch.setattr(send, "org_pause", unreadable)
    with pytest.raises(ConnectionError):
        box.press(draft_id)
    assert box.mailbox.sent == []
    # After the claim it stays `sending`, for reconcile, as after a crash (ADR 0035).
    assert box.get(draft_id).status == ("sending" if calls_that_work else "approved")


# --- opt-out --------------------------------------------------------------------------------


def test_an_opt_out_stops_every_channel_at_once_and_ends_queued_sends(box):
    drafts = [box.queued(), box.queued()]
    other = box.queued(sender="other@example.com")
    assert opt_out(box, drafts[0]) is True and opt_out(box, drafts[0]) is False
    assert not any(box.is_queued(d) for d in drafts) and box.is_queued(other)
    ended = box.rows("send.request_void")
    assert {r.payload["draft_id"] for r in ended} == {str(d) for d in drafts}
    assert {(r.actor, r.payload["reason"]) for r in ended} == {(REVIEWER, "opted_out")}
    [row] = box.rows("contact.opt_out")
    assert details(row.action, row.payload) == {"new_contact": False, "queued_ended": 2}
    box.now = MORNING
    assert box.press(drafts[0]).reason == "opted_out"


def test_opting_out_a_sender_who_is_no_contact_creates_one_without_consent(box):
    draft_id = box.draft(sender="New.Person@Example.com", contact=False)
    assert opt_out(box, draft_id) is True
    with box.session(box.owner) as s:
        contact = s.scalar(select(Contact))
    assert (contact.email, contact.consents, contact.opted_out) == ("new.person@example.com", [], True)
    [row] = box.rows("contact.opt_out")
    assert row.payload["new_contact"] is True and "example.com" not in str(row.payload).lower()


def test_pausing_needs_a_contact(box):
    draft_id = box.draft(contact=False)
    with pytest.raises(service.NoContact):
        pause_contact(box, draft_id)
    assert box.rows("contact.pause") == []


def test_granting_by_hand_lifts_a_revocation_and_nothing_else_does(box):
    with box.session(box.owner) as s:
        add_contact(s, consents=()).revoked = ["email", "sms"]
        s.commit()
        for consents, left in (((Channel.VOICE,), ["email", "sms"]), ((Channel.EMAIL,), ["sms"])):
            contact = upsert_contact(s, org_id=ORG, email=SENDER, consents=consents, actor="seed")
            assert contact.revoked == left


# --- the version of the org's pause ---------------------------------------------------------


def _set(session, paused, version):
    return service.set_org_pause(
        session, org_id=ORG, paused=paused, expected_version=version, actor=REVIEWER, now=NOW
    )


def test_a_stale_page_cannot_undo_a_newer_change(box):
    with box.session() as s:
        assert _set(s, True, 0) == (service.OrgPause(True, REVIEWER, NOW, 1), True)
        assert _set(s, True, 0)[1] is False  # asked for what is so: no change, no row
        _set(s, False, 1)
        _set(s, True, 2)
        with pytest.raises(service.Stale):
            _set(s, False, 1)  # it saw the first pause, not this one
        assert service.org_pause(s, ORG).paused
    assert len(box.rows("automation.pause")) == 2 and len(box.rows("automation.resume")) == 1


# --- the API --------------------------------------------------------------------------------


@pytest.fixture
def world(app_db):
    """(client, the owner's session factory). Ana owns acme, Carol reviews for it, Ben owns globex."""
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id=ORG, name="Acme", user_id=ANA, role="owner")
        orgs.add_member(s, org_id=ORG, name="Acme", user_id=CAROL, role="reviewer")
        orgs.add_member(s, org_id=OTHER_ORG, name="Globex", user_id=BEN, role="owner")
    return client_for(app, Keys()), owner


def draft_in(owner, org=ORG, **kw) -> DraftRecord:
    with owner() as s:
        bind_org(s, org)
        return add_draft(s, org_id=org, **kw)


def test_any_member_pauses_the_org_and_only_an_owner_resumes_it(world):
    client, _ = world
    start = client.get("/automation", headers=bearer(CAROL)).json()
    assert (start["paused"], start["version"], start["may_resume"]) == (False, 0, False)
    paused = client.post("/automation/pause", json={"expected_version": 0}, headers=bearer(CAROL))
    assert paused.status_code == 200 and paused.json()["changed_by_you"] is True

    seen = client.get("/automation", headers=bearer(ANA)).json()
    assert (seen["paused"], seen["changed_by"], seen["changed_by_you"]) == (True, str(CAROL), False)
    assert seen["changed_at"].startswith("2026-12-09T10:00") and seen["may_resume"] is True
    assert client.get("/automation", headers=bearer(BEN)).json()["paused"] is False  # another org

    body = {"expected_version": 1}
    assert client.post("/automation/resume", json=body, headers=bearer(CAROL)).status_code == 403
    stale = client.post("/automation/resume", json={"expected_version": 0}, headers=bearer(ANA))
    assert stale.status_code == 409
    assert client.post("/automation/resume", json=body, headers=bearer(ANA)).json()["paused"] is False


def test_the_contact_panel_and_its_actions(world):
    client, owner = world
    path = f"/messages/{draft_in(owner).message_id}/contact"

    def post(action, user=CAROL):
        response = client.post(f"{path}/{action}", headers=bearer(user))
        assert response.status_code == 200, response.text
        return response.json()

    shown = client.get(path, headers=bearer(CAROL)).json()
    assert (shown["email"], shown["known"], shown["consents"]) == (SENDER, True, ["email"])
    paused = post("pause")
    assert (paused["paused"], paused["paused_by"], paused["paused_by_you"]) == (True, str(CAROL), True)
    assert post("pause", ANA)["paused_by"] == str(CAROL)  # the first one stays
    resumed = post("resume", ANA)
    assert (resumed["paused"], resumed["paused_at"]) == (False, None)
    assert post("opt-out")["opted_out"] is True
    with owner() as s:
        bind_org(s, ORG)
        assert len(audit_rows(s, "contact.pause")) == len(audit_rows(s, "contact.resume")) == 1


def test_a_sender_who_is_no_contact_can_only_be_opted_out(world):
    client, owner = world
    path = f"/messages/{draft_in(owner, contact=False).message_id}/contact"
    assert client.get(path, headers=bearer()).json()["known"] is False
    assert client.post(f"{path}/pause", headers=bearer()).status_code == 409
    assert client.post(f"{path}/opt-out", headers=bearer()).json()["opted_out"] is True


def test_another_orgs_message_is_not_found_and_nothing_changes(world):
    client, owner = world
    path = f"/messages/{draft_in(owner).message_id}/contact"
    assert client.get(path, headers=bearer(BEN)).status_code == 404
    for action in ("pause", "resume", "opt-out"):
        assert client.post(f"{path}/{action}", headers=bearer(BEN)).status_code == 404
        assert client.post(f"{path}/{action}").status_code == 401
    with owner() as s:
        contact = s.scalar(select(Contact))
        assert not contact.paused and not contact.opted_out


def test_an_opt_out_or_pause_in_one_org_leaves_the_same_address_in_another(world):
    client, owner = world
    mine, theirs = draft_in(owner), draft_in(owner, OTHER_ORG)
    client.post(f"/messages/{mine.message_id}/contact/pause", headers=bearer(ANA))
    client.post(f"/messages/{mine.message_id}/contact/opt-out", headers=bearer(ANA))
    shown = client.get(f"/messages/{theirs.message_id}/contact", headers=bearer(BEN)).json()
    assert (shown["paused"], shown["opted_out"]) == (False, False)


def test_a_draft_says_why_it_cannot_leave(world):
    client, owner = world
    with owner() as s:
        bind_org(s, ORG)
        draft = approved(s)
        message_id = draft.message_id
    pending = draft_in(owner)

    def hold(draft_id=draft.id):
        return client.get(f"/drafts/{draft_id}", headers=bearer()).json()["send_hold"]

    assert hold() is None
    client.post("/automation/pause", json={"expected_version": 0}, headers=bearer())
    assert hold() == "org_paused" and hold(pending.id) is None
    answer = client.post(f"/drafts/{draft.id}/send", json={"expected_version": 2}, headers=bearer())
    assert answer.status_code == 409
    assert (answer.json()["outcome"], answer.json()["reason"]) == ("paused", "org_paused")
    client.post("/automation/resume", json={"expected_version": 1}, headers=bearer())
    client.post(f"/messages/{message_id}/contact/pause", headers=bearer())
    assert hold() == "contact_paused"
    client.post(f"/messages/{message_id}/contact/resume", headers=bearer())
    client.post(f"/messages/{message_id}/contact/opt-out", headers=bearer())
    assert hold() == "opted_out"


def test_the_demo_has_none_of_these_routes():
    demo = create_app(Settings.from_env({"DEMO_MODE": "true", "DEMO_SECRET": "s" * 32}))
    paths = [getattr(r, "path", "") for r in demo.routes]
    assert not [p for p in paths if "automation" in p or p.endswith(("/contact", "/opt-out"))]


def test_a_send_makes_no_pause_row(session, fake_provider):
    draft = approved(session)
    assert session.scalar(select(OrgAutomation)) is None
    assert do_send(session, fake_provider, draft).outcome == "sent"
    assert reload(session, draft.id).status == "sent"
