"""What #186 adds to queued sends: the worker's heartbeat, the SMTP login at the start, reason codes."""

from __future__ import annotations

import ast
import smtplib
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from app.cli import worker as cli
from app.db.models import AuditLog, Contact, SendWorker
from app.db.org import bind_org
from app.domain.consent import Channel
from app.domain.send_queue import WORKER_SEEN, worker_running
from app.domain.send_reasons import SEND_REASONS, reason_refs
from app.send import dispatch, service
from app.send.dispatch import LOOK_EVERY_S
from app.services import send_worker
from tests.factories import NOW, ORG, OTHER_ORG, SENDER
from tests.imap_server import DISCONNECTED
from tests.signin import ANA, bearer
from tests.test_automation import STOPS, box, draft_in, world  # noqa: F401
from tests.test_imap_smtp import ENV, server  # noqa: F401
from tests.test_send_layer import approved
from tests.test_send_queue import MORNING, REVIEWER, _settings

MINUTE = timedelta(minutes=1)


def seen(box, org=ORG):  # noqa: F811
    with box.session(box.owner) as s:
        bind_org(s, org)
        return send_worker.last_seen(s, org)


def advance(box, seconds):  # noqa: F811
    box.clock += seconds
    box.now += timedelta(seconds=seconds)


# --- the heartbeat --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ago", "running"),
    [(timedelta(0), True), (WORKER_SEEN, True), (WORKER_SEEN + timedelta(seconds=1), False), (-MINUTE, True)],
)
def test_a_worker_counts_as_running_for_three_minutes(ago, running):
    assert WORKER_SEEN == timedelta(minutes=3)
    assert worker_running(NOW - ago, NOW) is running
    assert worker_running(None, NOW) is False


def test_one_row_per_org_at_most_once_a_minute_and_no_audit_row(box, monkeypatch):  # noqa: F811
    writes, real = [], dispatch.beat

    def counted(*args):
        wrote = real(*args)
        writes.append(wrote)
        return wrote

    monkeypatch.setattr(dispatch, "beat", counted)
    dispatcher, start = box.dispatcher(), box.now
    for _ in range(25):  # two minutes of ticks
        dispatcher.tick()
        advance(box, LOOK_EVERY_S)
    assert writes == [True] * 3 and seen(box) == start + 2 * MINUTE
    with box.session(box.owner) as s:
        assert s.scalar(select(func.count()).select_from(SendWorker)) == 1
        assert s.scalar(select(func.count()).select_from(AuditLog)) == 0
    assert seen(box, OTHER_ORG) is None


def test_a_restart_or_a_second_worker_does_not_write_more_often(box):  # noqa: F811
    first, start = box.dispatcher(), box.now
    first.tick()
    advance(box, 30)
    box.dispatcher().tick()
    assert seen(box) == start


@pytest.mark.parametrize("stop", STOPS)
def test_it_is_written_while_paused(box, stop):  # noqa: F811
    draft_id = box.queued()
    STOPS[stop](box, draft_id)
    box.now = MORNING
    box.dispatcher().tick()
    assert seen(box) == MORNING and box.is_queued(draft_id)


def test_it_is_written_while_the_mailbox_is_down_and_the_rest_is_never_too_long(box):  # noqa: F811
    box.queued()
    box.now, box.mailbox.down = MORNING, True
    dispatcher, longest = box.dispatcher(), timedelta(0)
    for _ in range(40):  # until the pause after a failure is at its longest, five minutes
        before = seen(box)
        advance(box, max(dispatcher.tick(), 0.1))
        if before:
            longest = max(longest, box.now - before)
    assert dispatcher._failures >= 6 and longest <= 2 * MINUTE
    assert worker_running(seen(box), box.now)


def test_a_heartbeat_that_fails_stops_no_reply(box, monkeypatch):  # noqa: F811
    draft_id = box.queued()
    box.now = MORNING

    def broken(*args):
        raise ConnectionError(f"no answer for {SENDER}")

    monkeypatch.setattr(dispatch, "beat", broken)
    dispatcher = box.dispatcher()
    dispatcher.tick()
    advance(box, LOOK_EVERY_S)
    dispatcher.tick()
    assert box.get(draft_id).status == "sent"
    failing = [line for line in box.lines if "heartbeat" in line]
    assert failing == ["send worker heartbeat failing error=ConnectionError; retrying"]


def test_the_page_is_told_whether_a_worker_runs(world):  # noqa: F811
    client, owner = world
    with owner() as s:
        bind_org(s, ORG)
        draft = approved(s)
    pending = draft_in(owner)

    def told(draft_id=draft.id):
        return client.get(f"/drafts/{draft_id}", headers=bearer(ANA)).json()["send_worker"]

    def set_seen(org, at):
        with owner() as s:
            bind_org(s, org)
            s.merge(SendWorker(org_id=org, seen_at=at))
            s.commit()

    set_seen(OTHER_ORG, NOW)
    assert told() == {"running": False, "seen_at": None} and told(pending.id) is None
    set_seen(ORG, NOW - MINUTE)
    assert told()["running"] is True
    set_seen(ORG, NOW - 4 * MINUTE)
    assert told()["running"] is False and told()["seen_at"].startswith("2026-12-09T09:56")


# --- SMTP at the start ----------------------------------------------------------------------


def _start(monkeypatch, provider):
    monkeypatch.setattr(cli, "make_provider", lambda settings, *, require_send: provider)
    return cli._dispatcher(_settings(**ENV), None, ORG)


def test_the_smtp_login_is_tried_at_the_start_and_nothing_is_sent(monkeypatch, server):  # noqa: F811
    def never(*args):
        raise AssertionError("no envelope and no message at the start")

    provider = server.provider()
    opened, real = [], provider._open_smtp

    def watched(host, port):
        smtp = real(host, port)
        smtp.mail = smtp.rcpt = smtp.data = never
        opened.append(smtp)
        return smtp

    provider._open_smtp = watched
    assert _start(monkeypatch, provider) is not None
    assert len(opened) == 1 and server.sent == []


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        (smtplib.SMTPAuthenticationError(535, b"no such user inbox@example.com"), "refused the login"),
        (DISCONNECTED, "the SMTP login did not work (SMTPServerDisconnected)"),
        (smtplib.SMTPNotSupportedError("AUTH for inbox@example.com"), "did not work (SMTPNotSupportedError)"),
    ],
)
def test_a_bad_smtp_login_stops_the_start(monkeypatch, server, reply, said):  # noqa: F811
    server.login_reply = reply
    with pytest.raises(SystemExit) as stopped:
        _start(monkeypatch, server.provider())
    _says_little(stopped.value, said)


def test_an_smtp_server_that_cannot_be_reached_stops_the_start(monkeypatch, server):  # noqa: F811
    provider = server.provider()

    def unreachable(host, port):
        raise OSError(f"{host} refused {ENV['IMAP_USER']}")

    provider._open_smtp = unreachable
    with pytest.raises(SystemExit) as stopped:
        _start(monkeypatch, provider)
    _says_little(stopped.value, "could not be reached safely (OSError); check SMTP_HOST")


def _says_little(stopped: SystemExit, said: str) -> None:
    text = str(stopped)
    assert text.startswith("error: --send-queued cannot send: ") and said in text
    for secret in (ENV["IMAP_USER"], ENV["IMAP_PASSWORD"], "example.com", "no such user", "535"):
        assert secret not in text
    assert stopped.__cause__ is None and stopped.__suppress_context__


# --- reason codes ---------------------------------------------------------------------------


def test_every_reason_the_code_can_give_is_in_the_list():
    """Read from the source, so that a new reason cannot be forgotten here."""
    given = {f"no_consent_{c.value}" for c in Channel} | set(service._REFUSALS)
    tree = ast.parse(Path("app/domain/consent.py").read_text())
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "Decision" and len(call.args) > 1:
            if isinstance(call.args[1], ast.Constant):
                given |= {call.args[1].value} - {"ok"}
    from app.domain import consent
    from app.send import queue

    given |= set(consent.PAUSES) | {queue.EXPIRED, queue.DRAFT_CHANGED, queue.NOT_A_MEMBER}
    given |= {queue.HASH_MISMATCH, "no_contact"}
    assert given == SEND_REASONS


def test_a_reason_outside_the_list_gets_no_code():
    assert reason_refs("no_consent:email") == {k: "no_consent_email" for k in ("reason", "reason_code")}
    assert reason_refs("something_else") == {"reason": "something_else"}


def test_the_rows_of_a_queued_send_hold_their_codes(box):  # noqa: F811
    drafts = [box.queued(), box.queued(sender="other@example.com")]
    with box.session() as s:
        from app.services import automation

        message_id = box.get(drafts[0]).message_id
        automation.opt_out(s, org_id=ORG, message_id=message_id, actor=REVIEWER, now=box.now)
    box.set(update(Contact).values(consents=[]))
    box.now = MORNING
    dispatcher = box.dispatcher()
    dispatcher.tick(), dispatcher.tick()

    def codes(action):
        return [row.payload["reason_code"] for row in box.rows(action)]

    assert codes("send.queued") == ["quiet_hours"] * 2
    assert codes("send.request_void") == ["opted_out"]
    assert codes("send.blocked") == ["no_consent_email"]
