"""Thread fallback when Gmail rewrote our Message-ID (ADR 0023).

A candidate is the draft's message only if body hash, recipient set and subject all match. A person's
own reply in the same thread never counts as "sent".
"""

from __future__ import annotations

import base64
import email
from datetime import timedelta
from email import policy

import pytest

from app.domain.mail import OutboundMessage, SentCandidate
from app.domain.sending import (
    AMBIGUOUS,
    FOUND,
    MISS,
    match_thread_candidates,
    normalized_body_hash,
)
from app.mail.fake import FakeMailProvider
from app.mail.gmail import build_raw_message, parse_gmail_message
from app.services.review import load_message
from tests.factories import NOW, SENDER, audit_rows, reload
from tests.test_send_layer import LEASE, approved, do_reconcile, do_resolve, do_send

SUBJECT = "Re: Question about my order"


def cand(body="Hello", *, to=SENDER, subject=SUBJECT, pid="g-1", at=NOW):
    return SentCandidate(pid, subject, frozenset({to.lower()}), body, at)


# --- the pure rule ----------------------------------------------------------------------------


def test_one_full_match_is_found():
    m = match_thread_candidates([cand()], to=SENDER, subject=SUBJECT, body="Hello")
    assert (m.result, m.provider_id) == (FOUND, "g-1")


def test_line_endings_and_a_final_newline_do_not_matter_but_other_edits_do():
    assert normalized_body_hash("a\nb") == normalized_body_hash("a\r\nb\r\n")
    assert normalized_body_hash("a b") != normalized_body_hash("a  b")
    m = match_thread_candidates([cand("Hello\r\n")], to=SENDER, subject=SUBJECT, body="Hello")
    assert m.result == FOUND


@pytest.mark.parametrize("body", ["\nHello\nthere", "Hello\nthere ", " \n\nHello\nthere \n\n"])
def test_edge_whitespace_still_matches_after_the_gmail_round_trip(body):
    """What we send, read back the way Gmail's Sent copy is parsed (which strips the body)."""
    raw = build_raw_message(OutboundMessage(to=SENDER, subject=SUBJECT, body=body))
    sent = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    data = base64.urlsafe_b64encode(sent.get_content().encode()).decode()
    payload = {"mimeType": "text/plain", "headers": [], "body": {"data": data}}
    parsed = parse_gmail_message({"id": "g-1", "internalDate": "0", "payload": payload})
    m = match_thread_candidates([cand(parsed.body)], to=SENDER, subject=SUBJECT, body=body)
    assert m.result == FOUND


@pytest.mark.parametrize(
    "candidate",
    [
        cand(to="other@example.com"),  # someone else
        cand(subject="Re: Something else"),
    ],
)
def test_a_wrong_recipient_or_subject_is_a_miss(candidate):
    assert match_thread_candidates([candidate], to=SENDER, subject=SUBJECT, body="Hello").result == MISS


def test_same_subject_and_recipient_but_another_body_is_never_found():
    m = match_thread_candidates([cand("I will call you tomorrow.")], to=SENDER, subject=SUBJECT, body="Hello")
    assert m.result == AMBIGUOUS and m.provider_id is None and m.similar == 1


def test_two_full_matches_are_ambiguous():
    m = match_thread_candidates([cand(pid="g-1"), cand(pid="g-2")], to=SENDER, subject=SUBJECT, body="Hello")
    assert m.result == AMBIGUOUS and m.provider_id is None


def test_a_recipient_set_with_an_extra_address_does_not_match():
    extra = SentCandidate("g-1", SUBJECT, frozenset({SENDER, "boss@example.com"}), "Hello", NOW)
    assert match_thread_candidates([extra], to=SENDER, subject=SUBJECT, body="Hello").result == MISS


def test_no_candidates_is_a_miss():
    assert match_thread_candidates([], to=SENDER, subject=SUBJECT, body="Hello").result == MISS


# --- through the send layer ---------------------------------------------------------------------


@pytest.fixture
def clock():
    class Clock:
        now = NOW

        def __call__(self):
            return self.now

    return Clock()


@pytest.fixture
def provider(clock):
    p = FakeMailProvider(messages=[], clock=clock)
    p.rewrites_message_id = True  # Gmail replaced our Message-ID: find_sent is blind
    return p


def unknown_after_message_left(session, provider):
    draft = approved(session)
    provider.fail_next = "timeout_after_send"
    assert do_send(session, provider, draft).outcome == "send_unknown"
    return draft


def test_a_rewritten_message_id_is_found_in_the_thread_and_confirmed_without_a_new_send(session, provider):
    draft = unknown_after_message_left(session, provider)
    assert provider.find_sent(reload(session, draft.id).outbound_message_id) is None
    result = do_reconcile(session, provider, draft, NOW + timedelta(seconds=5))
    assert result.outcome == "sent"
    assert len(provider.records) == 1  # reconcile never sends
    d = reload(session, draft.id)
    assert d.status == "sent" and d.provider_message_id == "fake-sent-1"
    [fb] = audit_rows(session, "send.reconcile_fallback")
    assert fb.payload["result"] == FOUND and fb.payload["candidates"] == 1
    assert audit_rows(session, "send.reconciled")[0].payload["found_by"] == "reconcile+thread"


def test_a_manual_human_reply_in_the_thread_is_never_taken_for_the_send(session, provider):
    """The message did NOT leave. A person replied by hand after the claim, to the same recipient,
    with the same subject. The draft must not become `sent`."""
    draft = approved(session)
    provider.fail_next = "timeout_not_sent"  # nothing left
    assert do_send(session, provider, draft).outcome == "send_unknown"
    thread = load_message(session, reload(session, draft.id)).thread_id
    provider.add_manual_reply(
        thread,
        to=SENDER,
        subject=SUBJECT,
        body="Hi, I saw your question; calling you now.",
        at=NOW + timedelta(seconds=30),
    )
    result = do_reconcile(session, provider, draft, NOW + timedelta(minutes=1))
    assert result.outcome == "send_unknown"
    assert reload(session, draft.id).status == "send_unknown"
    [fb] = audit_rows(session, "send.reconcile_fallback")
    assert fb.payload["result"] == AMBIGUOUS and fb.payload["similar"] == 1
    # Resolve cannot confirm it either: not_sent is allowed after the lease, and a human reply
    # does not stop that; a resend is then checked again and still not "found".
    assert do_resolve(session, provider, draft, "not_sent", NOW + LEASE + timedelta(seconds=1)).outcome == (
        "send_failed"
    )
    assert len(provider.records) == 0


def test_a_manual_reply_with_the_same_body_text_still_needs_the_recipient_to_match(session, provider):
    draft = approved(session)
    provider.fail_next = "timeout_not_sent"
    do_send(session, provider, draft)
    thread = load_message(session, reload(session, draft.id)).thread_id
    provider.add_manual_reply(thread, to="someone.else@example.com", subject=SUBJECT, body=draft.body)
    result = do_reconcile(session, provider, draft, NOW + timedelta(minutes=1))
    assert result.outcome == "send_unknown"
    assert audit_rows(session, "send.reconcile_fallback")[0].payload["result"] == MISS


def test_a_message_before_the_claim_is_ignored(session, provider):
    draft = approved(session)
    provider.fail_next = "timeout_not_sent"
    do_send(session, provider, draft)
    thread = load_message(session, reload(session, draft.id)).thread_id
    old = NOW - timedelta(hours=3)
    provider.add_manual_reply(thread, to=SENDER, subject=SUBJECT, body=draft.body, at=old)
    result = do_reconcile(session, provider, draft, NOW + timedelta(minutes=1))
    assert result.outcome == "send_unknown"
    assert audit_rows(session, "send.reconcile_fallback")[0].payload["candidates"] == 0


def test_retry_after_a_rewrite_finds_the_message_and_does_not_send_twice(session, provider, clock):
    draft = unknown_after_message_left(session, provider)
    clock.now = NOW + LEASE + timedelta(minutes=1)
    # A reviewer resolves "not_sent" by mistake: the thread lookup still sees the message.
    assert do_resolve(session, provider, draft, "not_sent", clock.now).outcome == "sent"
    assert len(provider.records) == 1


def test_the_fallback_audit_row_holds_no_address_subject_or_body(session, provider):
    draft = unknown_after_message_left(session, provider)
    do_reconcile(session, provider, draft, NOW + timedelta(seconds=5))
    text = str([r.payload for r in audit_rows(session)])
    assert SENDER not in text and "Question about my order" not in text and draft.body not in text


def test_provider_without_a_thread_skips_the_fallback(session, provider):
    draft = unknown_after_message_left(session, provider)
    message = load_message(session, reload(session, draft.id))
    message.thread_id = ""
    session.commit()
    assert do_reconcile(session, provider, draft, NOW + timedelta(seconds=5)).outcome == "send_unknown"
    assert not audit_rows(session, "send.reconcile_fallback")


# --- Gmail: thread listing --------------------------------------------------------------------


def _b64(text: str) -> str:
    import base64

    return base64.urlsafe_b64encode(text.encode()).decode()


class _Exec:
    def __init__(self, result):
        self._r = result

    def execute(self):
        return self._r


class _Threads:
    def __init__(self, thread):
        self.thread, self.calls = thread, []

    def get(self, **kw):
        self.calls.append(kw)
        return _Exec(self.thread)


class _Svc:
    def __init__(self, threads):
        self._t = threads

    def users(self):
        return self

    def threads(self):
        return self._t


def _gmail_msg(mid, *, labels, to, subject, body, at_ms):
    return {
        "id": mid,
        "labelIds": labels,
        "internalDate": str(at_ms),
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "To", "value": to},
                {"name": "Subject", "value": subject},
                {"name": "From", "value": "me@example.com"},
            ],
            "body": {"data": _b64(body)},
        },
    }


def test_gmail_lists_only_sent_messages_of_the_thread_after_the_time():
    from app.mail.gmail import GmailProvider

    t0 = int(NOW.timestamp() * 1000)
    thread = {
        "messages": [
            _gmail_msg("old", labels=["SENT"], to=SENDER, subject=SUBJECT, body="x", at_ms=t0 - 600_000),
            _gmail_msg("in", labels=["INBOX"], to="me@example.com", subject="Q", body="q", at_ms=t0 + 1000),
            _gmail_msg(
                "ours",
                labels=["SENT"],
                to=f"Maria <{SENDER.upper()}>, boss@example.com",
                subject=SUBJECT,
                body="Hello\r\n",
                at_ms=t0 + 5000,
            ),
        ]
    }
    threads = _Threads(thread)
    provider = GmailProvider(_Svc(threads))
    [c] = provider.list_sent_in_thread("t-1", NOW)
    assert c.provider_id == "ours" and c.recipients == frozenset({SENDER, "boss@example.com"})
    assert threads.calls[0]["id"] == "t-1" and threads.calls[0]["format"] == "full"
    # Two recipients: this is not a one-recipient reply, so it can never be taken for ours.
    assert match_thread_candidates([c], to=SENDER, subject=SUBJECT, body="Hello").result == MISS
