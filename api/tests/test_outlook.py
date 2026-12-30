"""Outlook through Graph: recipients, the unsent draft, refusals, paging, throttling, tokens."""

from __future__ import annotations

import json
import logging
import stat
from datetime import timedelta

import httpx
import pytest

from app.config import Settings
from app.db.models import Message
from app.domain.mail import CUT_NOTE, MAX_BODY_CHARS, OutboundMessage, SendRejected
from app.mail.outlook import GraphError
from app.mail.outlook_auth import OutlookAuthError, TokenSource, authorize_device
from app.send.providers import make_provider
from tests.factories import NOW, reload
from tests.graph_server import TOKEN, Graph
from tests.test_send_layer import approved, do_send
from tests.test_send_mailbox import received_by

SINCE = NOW - timedelta(days=1)
OUT = OutboundMessage(
    to="customer@example.com",
    subject="Re: Hours",
    body="Nine to five.",
    thread_id="c-1",
    message_id="<draft-1@ai-inbox.invalid>",
    in_reply_to_provider_id="AAk=/in+1",
)


@pytest.fixture
def graph():
    graph = Graph(NOW)
    graph.deliver(
        "AAk=/in+1", NOW, sender="customer@example.com", subject="Hours", body="When?", conversation="c-1"
    )
    return graph


def calls(graph):
    return [f"{r.method} {r.url.path.rsplit('/', 1)[-1]}" for r in graph.requests]


# --- sending ---------------------------------------------------------------------------------


def test_only_the_stored_sender_gets_the_reply(graph):
    sent_id = graph.provider().send(OUT)
    sent = graph.folders["sentitems"][sent_id]
    assert sent["toRecipients"] == [{"emailAddress": {"address": OUT.to}}]
    assert sent["ccRecipients"] == sent["bccRecipients"] == []
    assert graph.folders["drafts"] == {}


@pytest.mark.parametrize("step", ["createReply", "patch"])
@pytest.mark.parametrize("failure", [500, 429, httpx.ReadTimeout("slow")])
def test_a_failure_before_send_is_a_refusal_and_leaves_no_draft(graph, step, failure):
    graph.fail[step] = failure
    with pytest.raises(SendRejected):
        graph.provider().send(OUT)
    assert graph.folders["drafts"] == {} and graph.folders["sentitems"] == {}
    assert "POST send" not in calls(graph)


def test_a_failed_delete_changes_nothing(graph, caplog):
    graph.fail.update(patch=400, delete=500)
    with pytest.raises(SendRejected):
        graph.provider().send(OUT)
    assert len(graph.folders["drafts"]) == 1 and calls(graph).count("POST send") == 0
    assert len([c for c in calls(graph) if c.startswith("DELETE")]) == 1


@pytest.mark.parametrize(
    "failure,refused",
    [
        (400, True),
        (403, True),
        (429, True),
        (408, False),
        (500, False),
        (503, False),
        (httpx.ReadTimeout("slow"), False),
        (httpx.ConnectError("down"), False),
    ],
)
def test_what_send_answers(graph, failure, refused):
    graph.fail["send"] = failure
    with pytest.raises(Exception) as caught:
        graph.provider().send(OUT)
    assert isinstance(caught.value, SendRejected) is refused
    assert calls(graph).count("POST send") == 1  # never retried
    # Deleted only when nothing can have left.
    assert len(graph.folders["drafts"]) == (0 if refused else 1)
    assert sum(c.startswith("DELETE") for c in calls(graph)) == int(refused)


def test_errors_and_logs_hold_no_token_or_body(graph, caplog):
    caplog.set_level(logging.DEBUG)
    graph.fail.update(send=500)
    with pytest.raises(GraphError) as caught:
        graph.provider().send(OUT)
    text = f"{caught.value!r} {caplog.text}"
    assert TOKEN not in text and "someone@example.com" not in text


def test_a_reply_from_the_send_layer_answers_the_stored_message(session, graph):
    provider = graph.provider()
    draft = approved(session, sender="customer@example.com")
    received_by(session, draft, provider=provider.mailbox)
    stored = session.get(Message, draft.message_id)
    stored.provider_id = "AAk=/in+1"  # the message in the inbox
    session.commit()
    assert do_send(session, provider, reload(session, draft.id)).outcome == "sent"
    assert any(c == "POST createReply" for c in calls(graph))


# --- reading ---------------------------------------------------------------------------------


def test_every_page_is_read(graph):
    for n in range(2, 6):
        graph.deliver(f"m{n}", NOW, sender="c@example.com", subject="s", body="b", conversation="c")
    graph.page_size = 2
    assert len(graph.provider().fetch_new(SINCE)) == 5


def test_a_page_link_to_another_host_is_not_followed(graph):
    def elsewhere(request):
        return httpx.Response(200, json={"value": [], "@odata.nextLink": "https://evil.example/x"})

    provider = graph.provider()
    provider._client = httpx.Client(transport=httpx.MockTransport(elsewhere))
    with pytest.raises(GraphError, match="another host"):
        provider.fetch_new(SINCE)


def test_a_throttled_read_waits_as_told(graph):
    graph.throttle = 2
    assert len(graph.provider().fetch_new(SINCE)) == 1
    assert graph.slept == [2, 2]


@pytest.mark.parametrize("throttle,retry_after", [(9, "2"), (1, "3600")])
def test_throttling_gives_up(graph, throttle, retry_after):
    graph.throttle, graph.retry_after = throttle, retry_after
    with pytest.raises(GraphError, match="429"):
        graph.provider().fetch_new(SINCE)
    assert len(graph.slept) <= 3


def test_html_and_long_bodies(graph):
    graph.folders["inbox"]["AAk=/in+1"]["body"] = {"contentType": "html", "content": "<p>Hi</p>"}
    assert graph.provider().fetch_new(SINCE)[0].body == "Hi"
    long = "a" * (MAX_BODY_CHARS + 1)
    graph.folders["inbox"]["AAk=/in+1"]["body"] = {"contentType": "text", "content": long}
    assert graph.provider().fetch_new(SINCE)[0].body.endswith(CUT_NOTE)


# --- sign-in ---------------------------------------------------------------------------------


def login(answers):
    seen = []

    def handle(request):
        seen.append(dict(httpx.QueryParams(request.content.decode())))
        status, body = answers.pop(0)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handle)), seen


TOKENS = {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600, "scope": "Mail.Send User.Read"}


def test_the_device_flow_stores_the_token_and_never_shows_the_device_code(tmp_path):
    client, _seen = login(
        [
            (200, {"device_code": "dev-secret", "user_code": "ABCD", "verification_uri": "https://x"}),
            (400, {"error": "authorization_pending"}),
            (200, TOKENS),
        ]
    )
    said, path = [], tmp_path / "token.json"
    authorize_device("client", path, say=said.append, client=client, sleep=lambda s: None)
    assert said == ["Open https://x and enter the code ABCD"]
    assert json.loads(path.read_text())["refresh_token"] == "r1"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]


def test_a_rotated_refresh_token_replaces_the_old_one(tmp_path):
    path = tmp_path / "token.json"
    path.write_text(json.dumps({"access_token": "old", "refresh_token": "r0", "expires_at": 0}))
    client, seen = login([(200, {**TOKENS, "refresh_token": "r2"})])
    source = TokenSource("client", path, client=client, clock=lambda: 1000.0)
    assert source.access_token() == "a1" and source.access_token() == "a1"  # asked once
    assert seen[0]["refresh_token"] == "r0" and json.loads(path.read_text())["refresh_token"] == "r2"
    assert source.granted("Mail.Send") and not source.granted("Mail.ReadWrite")


def test_a_refused_refresh_names_the_code_and_nothing_else(tmp_path):
    path = tmp_path / "token.json"
    path.write_text(json.dumps({"refresh_token": "refresh-secret"}))
    client, _ = login([(400, {"error": "invalid_grant", "error_description": "long text refresh-secret"})])
    with pytest.raises(OutlookAuthError, match="invalid_grant") as caught:
        TokenSource("client", path, client=client).access_token()
    assert "secret" not in str(caught.value)


def test_settings_and_the_send_permission(tmp_path):
    with pytest.raises(ValueError, match="OUTLOOK_CLIENT_ID"):
        Settings.from_env({"MAIL_PROVIDER": "outlook"})
    with pytest.raises(ValueError, match="OUTLOOK_CLIENT_ID"):
        Settings.from_env({"OUTLOOK_TOKEN_PATH": "/x"})
    env = {
        "MAIL_PROVIDER": "outlook",
        "OUTLOOK_CLIENT_ID": "client",
        "OUTLOOK_TOKEN_PATH": str(tmp_path / "token.json"),
    }
    with pytest.raises(OutlookAuthError, match="outlook_auth"):
        make_provider(Settings.from_env(env))
    (tmp_path / "token.json").write_text(json.dumps({"scope": "Mail.ReadWrite User.Read"}))
    with pytest.raises(RuntimeError, match="may not send"):
        make_provider(Settings.from_env(env))
    assert make_provider(Settings.from_env(env), require_send=False).name == "outlook"
