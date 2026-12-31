"""GET and POST /kb/documents (task 2.1). On Postgres the app is under row level security (the
`app_db` fixture)."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from sqlalchemy import func, select

from app.api import deps
from app.db.models import AuditLog, KbChunk, KbDocument
from app.db.org import bind_org
from app.domain.kb import MAX_KB_DOCUMENTS, MAX_KB_FILE_BYTES, has_room
from app.services import kb, orgs
from tests.signin import ANA, BEN, NOBODY, Keys, bearer, client_for
from tests.test_kb import FixedEmbedder

CAROL = NOBODY  # here a reviewer of acme
MARKER = "zebracrossing"  # in every refused file: it must come back nowhere


@pytest.fixture
def world(app_db):
    """(client, embedder, the owner's session factory). Ana owns acme, Carol reviews for it, Ben
    owns globex."""
    app, owner = app_db
    with owner() as s:
        orgs.add_member(s, org_id="acme", name="Acme", user_id=ANA, role="owner")
        orgs.add_member(s, org_id="acme", name="Acme", user_id=CAROL, role="reviewer")
        orgs.add_member(s, org_id="globex", name="Globex", user_id=BEN, role="owner")
    client = client_for(app, Keys())
    embedder = FixedEmbedder()
    client.app.dependency_overrides[deps.get_embedder] = lambda: embedder
    return client, embedder, owner


def upload(client, name="faq.md", content=b"Opening hours are nine to five.", user=ANA):
    headers = {**bearer(user), "X-File-Name": name}
    return client.post("/kb/documents", content=content, headers=headers)


def listed(client, user=ANA, **params) -> dict:
    response = client.get("/kb/documents", params=params, headers=bearer(user))
    assert response.status_code == 200
    return response.json()


def stored(owner, org="acme") -> tuple[int, int]:
    """(documents, chunks) of the org."""
    with owner() as s:
        bind_org(s, org)
        return tuple(
            s.scalar(select(func.count()).select_from(m).where(m.org_id == org))
            for m in (KbDocument, KbChunk)
        )


def rows(owner, action=None, org="acme") -> list[AuditLog]:
    with owner() as s:
        bind_org(s, org)
        query = select(AuditLog).where(AuditLog.org_id == org)
        if action:
            query = query.where(AuditLog.action == action)
        return list(s.scalars(query))


def fill(owner, count: int, org="acme") -> None:
    with owner() as s:
        bind_org(s, org)
        s.add_all(KbDocument(org_id=org, source=f"doc-{i}.md", sha256="0" * 64) for i in range(count))
        s.commit()


def test_room_is_needed_for_a_new_name_only():
    assert MAX_KB_DOCUMENTS == 50
    assert has_room(49, replacing=False) and not has_room(50, replacing=False)
    assert has_room(50, replacing=True)


def test_upload_replace_and_list(world):
    client, _, owner = world
    first = upload(client)
    assert first.status_code == 200
    assert first.json() == {"id": first.json()["id"], "name": "faq.md", "outcome": "created", "chunks": 1}
    assert upload(client).json()["outcome"] == "unchanged"
    assert upload(client, content=b"Closed on Sunday.").json()["outcome"] == "replaced"
    assert upload(client, "prices.txt").json()["outcome"] == "created"

    page = listed(client, CAROL)  # a reviewer may list
    assert [(d["name"], d["chunks"]) for d in page["items"]] == [("prices.txt", 1), ("faq.md", 1)]
    assert set(page["items"][0]) == {"id", "name", "created_at", "chunks"}
    assert page["next_cursor"] is None
    one = listed(client, limit=1)
    two = listed(client, limit=1, cursor=one["next_cursor"])
    assert [d["name"] for d in one["items"] + two["items"]] == ["prices.txt", "faq.md"]
    assert two["next_cursor"] is None
    assert {r.actor for r in rows(owner, "kb.ingest")} == {f"reviewer:{ANA}"}


def test_the_api_needs_a_signed_in_member(world):
    client, _, _ = world
    assert client.get("/kb/documents").status_code == 401
    assert client.post("/kb/documents", content=b"x").status_code == 401


def call_raw(
    app,
    headers: dict[str, str],
    pieces: int,
    size: int = 65_536,
    path: str = "/kb/documents",
    query: bytes = b"",
) -> tuple[int, int]:
    """(status, pieces of the body that were asked for), sent without a Content-Length."""
    asked, statuses = 0, []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query,
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }

    async def receive():
        nonlocal asked
        asked += 1
        return {"type": "http.request", "body": b"a" * size, "more_body": asked < pieces}

    async def send(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    asyncio.run(app(scope, receive, send))
    return statuses[0], asked


def test_the_body_is_not_read_for_anyone_but_an_owner(world):
    client, embedder, owner = world
    name = {"X-File-Name": "faq.md"}
    assert call_raw(client.app, name, 10) == (401, 0)
    assert call_raw(client.app, {**name, **bearer(CAROL)}, 10) == (403, 0)
    assert call_raw(client.app, {"X-File-Name": "a.exe", **bearer()}, 10) == (422, 0)
    declared = {**name, **bearer(), "Content-Length": str(MAX_KB_FILE_BYTES + 1)}
    assert call_raw(client.app, declared, 10) == (413, 0)
    assert embedder.calls == [] and stored(owner) == (0, 0)
    reasons = sorted(r.payload["reason"] for r in rows(owner, "kb.upload_refused"))
    assert reasons == ["bad_name", "not_owner", "too_large"]


def test_reading_stops_at_the_cap_without_a_content_length(world):
    client, embedder, owner = world
    status, asked = call_raw(client.app, {"X-File-Name": "faq.md", **bearer()}, pieces=1000)
    assert status == 413
    assert asked == MAX_KB_FILE_BYTES // 65_536 + 1  # the piece that went over, and no more
    assert embedder.calls == [] and stored(owner) == (0, 0)
    [row] = rows(owner, "kb.upload_refused")
    assert row.payload["size_bytes"] == asked * 65_536


def test_a_file_of_exactly_the_cap_is_taken(world):
    client, _, _ = world
    content = ("word " * 199 + "end.\n\n") * 300
    assert upload(client, content=content[:MAX_KB_FILE_BYTES].encode()).status_code == 200
    assert upload(client, "big.md", content=content[: MAX_KB_FILE_BYTES + 1].encode()).status_code == 413


@pytest.mark.parametrize(
    ("name", "content", "status", "reason"),
    [
        (f"{MARKER}.exe", b"text", 422, "bad_name"),
        (f"{MARKER} 555-0134.md", b"text", 422, "bad_name"),
        ("faq.md", f"{MARKER}\x00".encode(), 422, "bad_content"),
        ("faq.md", MARKER.encode() + b"\xff\xfe", 422, "bad_content"),
        ("faq.md", b"  \n\n  ", 422, "bad_content"),
        ("faq.md", MARKER.encode() * 20_000, 413, "too_large"),
    ],
)
def test_a_bad_file_stores_nothing_and_is_not_quoted(world, name, content, status, reason):
    client, embedder, owner = world
    response = upload(client, name, content)
    assert response.status_code == status
    assert MARKER not in response.text
    assert embedder.calls == [] and stored(owner) == (0, 0)
    [row] = rows(owner, "kb.upload_refused")
    assert row.payload["reason"] == reason
    assert set(row.payload) == {"org_id", "reason", "size_bytes"}
    assert MARKER not in json.dumps([[r.actor, r.entity, r.payload] for r in rows(owner)])


@pytest.mark.parametrize("replacing", [False, True])
def test_a_failed_embedding_stores_nothing_and_is_not_quoted(world, replacing):
    client, embedder, owner = world
    if replacing:
        upload(client, content=b"The old text.")
    before = stored(owner)
    # The second batch fails, after the first one succeeded.
    content = "\n\n".join(f"{MARKER} {i} " + "word " * 200 for i in range(40)).encode()
    calls = []

    def fail_second():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError(f"the model said {MARKER}")

    embedder.on_call = fail_second
    response = upload(client, content=content)
    assert response.status_code == 502 and MARKER not in response.text
    assert stored(owner) == before
    assert rows(owner, "kb.upload_refused")[-1].payload["reason"] == "embedding_failed"
    assert MARKER not in json.dumps([[r.actor, r.entity, r.payload] for r in rows(owner)])


def test_the_limit_is_checked_before_embedding_and_a_replacement_is_allowed(world):
    client, embedder, owner = world
    upload(client)
    fill(owner, MAX_KB_DOCUMENTS - 1)
    embedder.calls.clear()

    response = upload(client, "one-more.md", f"{MARKER} text".encode())
    assert response.status_code == 409 and MARKER not in response.text
    assert embedder.calls == [] and stored(owner)[0] == MAX_KB_DOCUMENTS
    assert rows(owner, "kb.upload_refused")[-1].payload["reason"] == "limit"

    assert upload(client, content=b"New hours.").json()["outcome"] == "replaced"
    assert stored(owner)[0] == MAX_KB_DOCUMENTS
    assert upload(client, "one-more.md", user=BEN).status_code == 200  # another org's limit is its own


def test_two_uploads_at_once_cannot_pass_the_limit(world, monkeypatch, request):
    """The first upload is held after counting and inserting, before its commit. The second, already
    embedded, must wait for it and then find no room. Without the lock it would not wait."""
    if "sqlite" in request.node.name:
        pytest.skip("the lock is Postgres's; SQLite takes one writer at a time")
    client, embedder, owner = world
    fill(owner, MAX_KB_DOCUMENTS - 1)
    both_embedded = threading.Barrier(2, timeout=30)  # so both have passed the first check
    inside, release = threading.Event(), threading.Event()
    embedder.on_call = both_embedded.wait
    real_record = kb.record

    def held(session, **row):
        if row["action"] == "kb.ingest" and not inside.is_set():
            inside.set()
            assert release.wait(30)
        return real_record(session, **row)

    monkeypatch.setattr(kb, "record", held)
    statuses = {}

    def run(name):
        statuses[name] = upload(client, name).status_code

    threads = [threading.Thread(target=run, args=(n,)) for n in ("first.md", "second.md")]
    for thread in threads:
        thread.start()
    assert inside.wait(30)
    threads[0].join(2)
    threads[1].join(2)
    assert statuses == {}  # the other one is waiting for the lock
    release.set()
    for thread in threads:
        thread.join(30)
    assert sorted(statuses.values()) == [200, 409]
    assert stored(owner)[0] == MAX_KB_DOCUMENTS


def test_another_orgs_documents_are_never_listed_or_replaced(world):
    client, _, owner = world
    mine = upload(client, content=b"Acme only.").json()
    theirs = upload(client, content=b"Globex only.", user=BEN).json()
    assert theirs["outcome"] == "created" and theirs["id"] != mine["id"]
    upload(client, "acme-notes.md")

    assert [d["id"] for d in listed(client, BEN)["items"]] == [theirs["id"]]
    assert theirs["id"] not in {d["id"] for d in listed(client)["items"]}
    assert upload(client, content=b"Acme changed.").json()["id"] == mine["id"]
    with owner() as s:
        bind_org(s, "globex")
        assert s.scalars(select(KbChunk.text).where(KbChunk.org_id == "globex")).all() == ["Globex only."]
