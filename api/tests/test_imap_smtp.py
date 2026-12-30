"""IMAP/SMTP: TLS, parsing, limits, the SMTP failure table, the Sent copy (task 2.7)."""

from __future__ import annotations

import smtplib
import ssl
from datetime import timedelta

import pytest

from app.config import Settings
from app.domain.mail import CUT_NOTE, MAX_BODY_CHARS, OutboundMessage, SendRejected
from app.mail import imap_smtp
from app.mail.imap_smtp import TOO_LARGE_NOTE, parse_message
from app.send import service as send
from app.send.providers import make_provider
from app.services import ingest
from app.services.ingest import fetch_and_store
from tests.factories import NOW, ORG, audit_rows, reload
from tests.imap_server import DISCONNECTED, SETTINGS, MailServer
from tests.test_send_layer import LEASE, approved, do_resolve, do_send
from tests.test_send_mailbox import received_by

SINCE = NOW - timedelta(days=1)
OUT = OutboundMessage(
    to="customer@example.com",
    subject="Re: Hours",
    body="Nine to five. Zoë",
    thread_id="<root@example.com>",
    in_reply_to="<parent@example.com>",
    references="<parent@example.com>",
    message_id="<draft-1@ai-inbox.invalid>",
)
ENV = {
    "MAIL_PROVIDER": "imap",
    "IMAP_HOST": "imap.example.com",
    "IMAP_USER": "owner@example.com",
    "IMAP_PASSWORD": "imap-secret-password",
    "SMTP_HOST": "smtp.example.com",
}


@pytest.fixture
def server():
    return MailServer()


# --- TLS -------------------------------------------------------------------------------------


def test_tls_is_verified():
    context = imap_smtp.tls_context()
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname


@pytest.mark.parametrize("port,expected", [(465, "SMTP_SSL"), (587, "SMTP")])
def test_smtp_is_encrypted_on_every_port(monkeypatch, port, expected):
    made = []

    class Stub:
        def __init__(self, host, port, *, context=None, timeout):
            made.append((type(self).__name__, context, timeout))

        def starttls(self, *, context):
            made.append(("starttls", context, None))

    monkeypatch.setattr(imap_smtp.smtplib, "SMTP_SSL", type("SMTP_SSL", (Stub,), {}))
    monkeypatch.setattr(imap_smtp.smtplib, "SMTP", type("SMTP", (Stub,), {}))
    imap_smtp.open_smtp("smtp.example.com", port)
    assert made[0][0] == expected and made[-1][1].verify_mode is ssl.CERT_REQUIRED
    assert made[0][2] == imap_smtp.TIMEOUT_S


def test_a_server_without_starttls_gets_nothing(server):
    provider = server.provider()

    def refuses(host, port):
        raise smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")

    provider._open_smtp = refuses
    with pytest.raises(SendRejected):
        provider.send(OUT)
    assert server.sent == []


# --- the SMTP failure table ------------------------------------------------------------------


@pytest.mark.parametrize(
    "step,reply",
    [
        ("login_reply", smtplib.SMTPAuthenticationError(535, b"no")),
        ("login_reply", DISCONNECTED),
        ("mail_reply", (550, b"no")),
        ("mail_reply", DISCONNECTED),
        ("rcpt_reply", (450, b"later")),
        ("rcpt_reply", TimeoutError()),
        ("data_reply", smtplib.SMTPDataError(554, b"no")),
        ("data_reply", (451, b"later")),
        ("data_reply", (552, b"too big")),
    ],
)
def test_a_certain_refusal(server, step, reply):
    setattr(server, step, reply)
    with pytest.raises(SendRejected):
        server.provider().send(OUT)
    assert server.sent == []


@pytest.mark.parametrize("reply", [DISCONNECTED, TimeoutError(), OSError("reset"), (-1, b""), (354, b"")])
def test_an_unclear_end_of_data_is_not_a_refusal(server, reply):
    server.data_reply = reply
    with pytest.raises(Exception) as caught:
        server.provider().send(OUT)
    assert not isinstance(caught.value, SendRejected)


def test_a_header_that_cannot_be_built_sends_nothing(server):
    with pytest.raises(SendRejected):
        server.provider().send(OutboundMessage(to="a@example.com", subject="x\r\nBcc: b", body="b"))
    assert server.sent == []


@pytest.mark.parametrize("breaks", ["quit", "append"])
def test_nothing_after_250_makes_it_an_error(server, breaks):
    server.quit_reply = DISCONNECTED if breaks == "quit" else None
    server.append_fails = breaks == "append"
    assert server.provider().send(OUT) == OUT.message_id
    assert len(server.sent) == 1


# --- the Sent copy and threads ---------------------------------------------------------------


@pytest.mark.parametrize("saves", [True, False])
def test_the_sent_folder_holds_one_copy(server, saves):
    server.saves_sent_itself = saves
    provider = server.provider()
    provider.send(OUT)
    assert len(server.folders['"Sent Items"']) == 1
    assert provider.find_sent(OUT.message_id) == OUT.message_id
    assert provider.find_sent("<draft@ai-inbox.invalid>") is None


def test_the_reply_names_the_root_and_the_parent(server):
    server.provider().send(OUT)
    sent = imap_smtp.email.message_from_bytes(server.sent[0])
    assert sent["References"].split() == ["<root@example.com>", "<parent@example.com>"]
    assert sent["In-Reply-To"] == "<parent@example.com>" and sent["From"] == SETTINGS.smtp_from
    assert server.sent[0].isascii()


# --- reading ---------------------------------------------------------------------------------


def parsed(raw: bytes, **kw):
    return parse_message(raw, provider_id="7.1", received_at=NOW, **kw)


@pytest.mark.parametrize(
    "headers,expected",
    [
        (b"References: <a@x> <b@x>\r\nIn-Reply-To: <b@x>\r\nMessage-ID: <c@x>", "<a@x>"),
        (b"In-Reply-To: <b@x>\r\nMessage-ID: <c@x>", "<b@x>"),
        (b"Message-ID: <c@x>", "<c@x>"),
        (b"Subject: none", "7.1"),
    ],
)
def test_the_thread_is_the_first_message(headers, expected):
    assert parsed(headers + b"\r\n\r\nhi").thread_id == expected


def test_a_long_thread_id_is_hashed_not_cut():
    message = parsed(b"Message-ID: <" + b"a" * 300 + b"@x>\r\n\r\nhi")
    assert message.thread_id.startswith("sha256:") and len(message.thread_id) <= 255


def test_a_long_body_is_cut_and_says_so():
    message = parsed(b"Subject: x\r\n\r\n" + b"a" * (MAX_BODY_CHARS + 10))
    assert message.body == "a" * MAX_BODY_CHARS + CUT_NOTE


@pytest.mark.parametrize(
    "raw",
    [
        b"Content-Type: text/plain; charset=no-such-charset\r\n\r\nhello",
        b"From: =?bad?q?x\r\nContent-Type: multipart/mixed\r\n\r\nno boundary",
        b"Message-ID: <[\r\n\r\n\xff\xfe",
        b"",
    ],
)
def test_malformed_mail_still_becomes_a_message(raw):
    assert parsed(raw).provider_id == "7.1"


def test_html_only_mail_becomes_text():
    assert parsed(b"Content-Type: text/html\r\n\r\n<p>Hi <b>there</b></p>").body == "Hi there"


def test_an_oversize_message_is_stored_with_a_note_and_not_downloaded(server):
    uid = server.deliver("c@example.com", "Big", "secret body", NOW, attachment=("a.pdf", b"%PDF"))
    server.sizes[uid] = imap_smtp.MAX_MESSAGE_BYTES + 1
    [message] = server.provider().fetch_new(SINCE)
    assert message.body == TOO_LARGE_NOTE and message.attachments == () and message.subject == "Big"
    assert not any("BODY.PEEK[])" in c for c in server.commands)


def test_fetch_filters_on_the_time_not_only_the_day(server):
    server.deliver("c@example.com", "Before", "x", SINCE - timedelta(hours=1))
    server.deliver("c@example.com", "After", "x", SINCE + timedelta(hours=1))
    assert [m.subject for m in server.provider().fetch_new(SINCE)] == ["After"]


# --- a UIDVALIDITY reset ---------------------------------------------------------------------


@pytest.mark.parametrize("message_id,stored_again", [("<one@example.com>", 0), ("", 1)])
def test_a_uidvalidity_reset_stores_again_only_without_a_message_id(
    session, server, message_id, stored_again
):
    server.deliver("c@example.com", "Hi", "Hello", NOW, message_id=message_id)
    provider = server.provider()
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == 1
    server.uidvalidity = 8
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == stored_again


def test_the_same_message_id_with_other_text_is_stored(session, server):
    for body in ("first", "second", "second"):
        server.deliver("c@example.com", "Hi", body, NOW, message_id="<one@example.com>")
    assert fetch_and_store(session, server.provider(), org_id=ORG, since=SINCE).stored == 2


# --- sending through the send layer ----------------------------------------------------------


def test_the_receiving_mailbox_sends_and_another_does_not(session, server):
    provider = server.provider()
    draft = approved(session)
    with pytest.raises(send.SendRefused):  # stored from `fake`
        do_send(session, provider, draft)
    assert server.sent == []
    received_by(session, draft, provider=provider.mailbox)
    assert do_send(session, provider, reload(session, draft.id)).outcome == "sent"
    assert len(server.sent) == 1


def test_not_sent_is_refused_and_sent_is_accepted(session, server):
    provider = server.provider()
    draft = approved(session)
    received_by(session, draft, provider=provider.mailbox)
    server.data_reply = DISCONNECTED
    assert do_send(session, provider, reload(session, draft.id)).outcome == "send_unknown"
    later = NOW + LEASE * 2
    with pytest.raises(send.Conflict, match="reply by hand"):
        do_resolve(session, provider, draft, "not_sent", later)
    assert reload(session, draft.id).status == "send_unknown"
    assert do_resolve(session, provider, draft, "sent", later).outcome == "sent"
    assert len(audit_rows(session, "send.resolve")) == 1


# --- settings --------------------------------------------------------------------------------


def test_settings_and_their_defaults():
    account = Settings.from_env(ENV).imap_smtp
    assert (account.imap_port, account.smtp_port) == (993, 465)
    assert account.smtp_user == account.smtp_from == ENV["IMAP_USER"]
    assert account.smtp_password == ENV["IMAP_PASSWORD"]
    assert make_provider(Settings.from_env(ENV)).mailbox.startswith("imap:")
    assert Settings.from_env({}).imap_smtp is None


def test_passwords_are_never_in_a_repr():
    settings = Settings.from_env({**ENV, "SMTP_USER": "u", "SMTP_PASSWORD": "smtp-secret-password"})
    assert "secret" not in repr(settings) + repr(settings.imap_smtp)


@pytest.mark.parametrize(
    "env,named",
    [
        ({"MAIL_PROVIDER": "imap"}, "IMAP_HOST"),
        ({"IMAP_HOST": "imap.example.com"}, "SMTP_HOST"),
        ({**ENV, "SMTP_USER": "u"}, "SMTP_PASSWORD"),
        ({**ENV, "IMAP_USER": "owner"}, "SMTP_FROM"),
        ({**ENV, "SMTP_PORT": "x"}, "SMTP_PORT"),
    ],
)
def test_a_half_set_group_stops_the_start(env, named):
    with pytest.raises(ValueError, match=named) as caught:
        Settings.from_env(env)
    assert "secret" not in str(caught.value)


def _downloads(server):
    """The UIDs whose text (whole or headers) was asked for."""
    return [c.split("'")[1] for c in server.commands if "BODY.PEEK" in c]


def test_a_second_fetch_downloads_no_bodies(session):
    server = MailServer()
    first = server.deliver("a@example.com", "One", "body", NOW)
    provider = server.provider()
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == 1
    assert _downloads(server) == [str(first)]

    server.commands.clear()
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == 0
    assert _downloads(server) == []

    second = server.deliver("a@example.com", "Two", "other body", NOW)
    server.commands.clear()
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == 1
    assert _downloads(server) == [str(second)]


def test_a_message_that_was_not_stored_is_offered_again(session, monkeypatch):
    server = MailServer()
    uid = server.deliver("a@example.com", "One", "body", NOW, attachment=("a.pdf", b"%PDF-1"))
    provider = server.provider()

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(ingest, "store_documents", broken)
        with pytest.raises(RuntimeError):
            fetch_and_store(session, provider, org_id=ORG, since=SINCE)
    server.commands.clear()
    assert fetch_and_store(session, provider, org_id=ORG, since=SINCE).stored == 1
    assert _downloads(server) == [str(uid)]


def test_no_transaction_is_open_during_a_download(session):
    server = MailServer()
    server.deliver("a@example.com", "One", "body", NOW)
    server.deliver("a@example.com", "Two", "body two", NOW)
    provider = server.provider()
    fetch_and_store(session, provider, org_id=ORG, since=SINCE)
    server.deliver("a@example.com", "Three", "body three", NOW)
    open_during = []
    read = provider._raw

    def watched(*args):
        open_during.append(session.in_transaction())
        return read(*args)

    provider._raw = watched
    fetch_and_store(session, provider, org_id=ORG, since=SINCE)
    assert open_during == [False]
