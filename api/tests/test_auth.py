"""Sign-in with Supabase access tokens, and who a signed-in user may act for (ADR 0025).

The keys are made here; nothing reaches the network."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from app.api import deps
from app.auth import tokens
from app.auth.tokens import InvalidToken, KeysUnavailable
from app.cli import create_org
from app.config import Settings
from app.db.models import AuditLog, DraftRecord, Member, Org
from app.db.org import bind_org, bind_user
from app.db.session import make_sessionmaker
from app.main import create_app
from app.services import orgs
from tests.factories import NOW, add_draft
from tests.pg import URL as PG_URL
from tests.pg import drop_everything, empty_database, needs_postgres
from tests.signin import (
    ANA,
    BEN,
    EC_KEY,
    NOBODY,
    OTHER_KEY,
    RSA_KEY,
    SUPABASE,
    Keys,
    bearer,
    jwk,
    token,
)


@pytest.mark.parametrize("key, algorithm, kid", [(EC_KEY, "ES256", "ec"), (RSA_KEY, "RS256", "rsa")])
def test_a_good_token_names_its_user(key, algorithm, kid):
    assert Keys().verifier().user_id(token(key=key, algorithm=algorithm, kid=kid)) == ANA


BAD = {
    "wrong key": lambda: token(key=OTHER_KEY),
    "symmetric algorithm": lambda: token(key="k" * 64, algorithm="HS256"),
    "no signature": lambda: token(key=None, algorithm="none"),
    "key of another algorithm": lambda: token(key=RSA_KEY, algorithm="RS256", kid="ec"),
    "unaccepted algorithm": lambda: token(key=RSA_KEY, algorithm="RS512", kid="rsa"),
    "wrong issuer": lambda: token(iss="https://evil.supabase.test/auth/v1"),
    "wrong audience": lambda: token(aud="anon"),
    "expired": lambda: token(exp=int(time.time()) - 60),
    "no exp": lambda: token(drop=["exp"]),
    "no sub": lambda: token(drop=["sub"]),
    "no iss": lambda: token(drop=["iss"]),
    "no aud": lambda: token(drop=["aud"]),
    "sub not a uuid": lambda: token(sub="ana"),
    "unknown key id": lambda: token(kid="nope"),
    "not a token": lambda: "abc.def",
}


@pytest.mark.parametrize("kind", BAD)
def test_a_bad_token_is_refused(kind):
    with pytest.raises(InvalidToken):
        Keys().verifier().user_id(BAD[kind]())


@pytest.mark.parametrize("seconds_past, accepted", [(9, True), (11, False)])
def test_expiry_allows_ten_seconds_of_clock_difference(monkeypatch, seconds_past, accepted):
    now = int(time.time())

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(now, tz or UTC)

    monkeypatch.setattr("jwt.api_jwt.datetime", Frozen)
    expired = token(exp=now - seconds_past)
    if accepted:
        assert Keys().verifier().user_id(expired) == ANA
    else:
        with pytest.raises(InvalidToken):
            Keys().verifier().user_id(expired)


def test_keys_are_cached_and_unknown_ids_cannot_force_fetches():
    keys = Keys()
    verifier = keys.verifier()
    for _ in range(3):
        verifier.user_id(token())
    for n in range(20):
        with pytest.raises(InvalidToken):
            verifier.user_id(token(kid=f"random-{n}"))
    assert keys.fetches == 1
    keys.now += tokens.MIN_REFETCH_S
    with pytest.raises(InvalidToken):
        verifier.user_id(token(kid="random"))
    assert keys.fetches == 2


def test_a_rotated_key_is_picked_up():
    keys = Keys()
    verifier = keys.verifier()
    verifier.user_id(token())
    keys.document = {"keys": [jwk(OTHER_KEY, "new", "ES256")]}
    keys.now += tokens.MIN_REFETCH_S
    assert verifier.user_id(token(key=OTHER_KEY, kid="new")) == ANA


def test_unreachable_keys_refuse_and_stale_keys_are_not_used():
    keys = Keys()
    keys.down = True
    verifier = keys.verifier()
    for _ in range(5):
        with pytest.raises(KeysUnavailable):
            verifier.user_id(token())
    assert keys.fetches == 1  # a dead endpoint is not hammered either
    keys.down, keys.now = False, keys.now + tokens.MIN_REFETCH_S
    verifier.user_id(token())
    keys.down, keys.now = True, keys.now + tokens.CACHE_S
    with pytest.raises(KeysUnavailable):
        verifier.user_id(token())


def test_private_or_unusable_entries_are_ignored():
    keys = Keys()
    good = jwk(EC_KEY, "ec", "ES256")
    keys.document = {"keys": [{**good, "d": "AAAA"}, {**good, "use": "enc"}, {"kty": "oct", "kid": "ec"}]}
    with pytest.raises(InvalidToken):
        keys.verifier().user_id(token())


# --- the review API --------------------------------------------------------------------------------


def _client(factory, keys: Keys, **env: str) -> TestClient:
    settings = Settings.from_env({"SUPABASE_URL": SUPABASE, **env})
    app = create_app(settings)
    verifier = keys.verifier()

    def session():
        with factory() as s:
            yield s

    app.dependency_overrides = {
        deps.get_settings: lambda: settings,
        deps.get_session: session,
        deps.get_verifier: lambda: verifier,
        deps.get_clock: lambda: lambda: NOW,
    }
    return TestClient(app)


def _two_orgs(factory) -> dict[str, str]:
    """Ana in acme, Ben in globex, a draft each. Returns org -> draft id."""
    with factory() as s:
        for user, org in ((ANA, "acme"), (BEN, "globex")):
            orgs.add_member(s, org_id=org, name="", user_id=user, role="reviewer")
        drafts = {}
        for org in ("acme", "globex"):
            bind_org(s, org)
            drafts[org] = str(add_draft(s, org_id=org).id)
        s.commit()
    return drafts


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def api(request, engine):
    """(client, draft ids, owner's session factory). On Postgres the app connects as inbox_app,
    so the membership lookup and the drafts are under row level security."""
    if request.param == "sqlite":
        factory = make_sessionmaker(engine)
        yield _client(factory, Keys()), _two_orgs(factory), factory
        return
    owner = empty_database()
    from alembic import command

    from tests.test_migrations import _config

    command.upgrade(_config(PG_URL.replace("%", "%%")), "head")
    with owner.begin() as conn:
        conn.execute(text("ALTER ROLE inbox_app LOGIN PASSWORD 'test-only-password'"))
    app_engine = create_engine(make_url(PG_URL).set(username="inbox_app", password="test-only-password"))
    drafts = _two_orgs(make_sessionmaker(owner))
    yield _client(make_sessionmaker(app_engine), Keys()), drafts, make_sessionmaker(owner)
    app_engine.dispose()
    drop_everything(owner)
    owner.dispose()


def test_a_member_sees_only_their_org_whatever_else_they_send(api):
    client, drafts, _ = api
    sent = {
        **bearer(user_metadata={"org_id": "globex"}, org_id="globex"),
        "X-Dev-Org": "globex",
        "X-Dev-Reviewer": "ben",
        "X-Org-Id": "globex",
    }
    listed = client.get("/drafts?org_id=globex", headers=sent)
    assert [d["id"] for d in listed.json()["items"]] == [drafts["acme"]]
    assert client.get(f"/drafts/{drafts['globex']}", headers=sent).status_code == 404
    for action, body in (("approve", {}), ("reject", {"reason": "x"}), ("send", {})):
        response = client.post(
            f"/drafts/{drafts['globex']}/{action}", json={"expected_version": 1, **body}, headers=sent
        )
        assert response.status_code == 404, action
    body = {"expected_version": 1, "org_id": "globex"}
    assert client.post(f"/drafts/{drafts['acme']}/approve", json=body, headers=sent).status_code == 422


def test_a_review_is_recorded_under_the_user_and_org(api):
    client, drafts, owner = api
    response = client.post(
        f"/drafts/{drafts['acme']}/approve", json={"expected_version": 1}, headers=bearer()
    )
    assert response.status_code == 200, response.text
    with owner() as s:
        [row] = s.scalars(select(AuditLog).where(AuditLog.action == "draft.approve")).all()
        assert (row.org_id, row.actor) == ("acme", f"reviewer:{ANA}")
        assert s.get(DraftRecord, uuid.UUID(drafts["globex"])).status == "pending"


def test_no_membership_bad_token_and_no_token(api):
    client, _, _ = api
    assert client.get("/drafts", headers=bearer(NOBODY)).status_code == 403
    refused = client.get("/drafts", headers=bearer(aud="anon"))
    assert refused.status_code == 401 and refused.headers["www-authenticate"] == "Bearer"
    assert client.get("/drafts").status_code == 401
    assert client.get("/drafts", headers={"Authorization": "Basic abc"}).status_code == 401


def test_unreachable_keys_deny_the_request(engine):
    keys = Keys()
    keys.down = True
    client = _client(make_sessionmaker(engine), keys)
    assert client.get("/drafts", headers=bearer()).status_code == 503


OLD_HEADERS = {"X-Dev-Reviewer": "ana", "X-Dev-Org": "acme"}


@pytest.mark.parametrize("supabase", [SUPABASE, ""])
@pytest.mark.parametrize("app_env", [None, "", "development", "production"])
def test_every_review_endpoint_needs_a_valid_token_and_ignores_the_old_headers(engine, app_env, supabase):
    env = {"SUPABASE_URL": supabase, "DEV_REVIEWER_HEADER_ENABLED": "true"}
    if app_env is not None:
        env["APP_ENV"] = app_env
    client = _client(make_sessionmaker(engine), Keys(), **env)
    if not supabase:  # nothing to check a token against
        del client.app.dependency_overrides[deps.get_verifier]
    operations = [
        (method, path)
        for path, item in client.app.openapi()["paths"].items()
        for method in item
        if path != "/health"
    ]
    assert len(operations) > 20
    refused = [{}, OLD_HEADERS, {**OLD_HEADERS, **bearer(exp=1)}, {"Authorization": "Basic abc"}]
    if not supabase:
        refused.append(bearer())
    for method, path in operations:
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)
        for headers in refused:
            response = client.request(method, url, headers=headers, json={})
            assert response.status_code == 401, (method, path, headers.keys())


@pytest.mark.parametrize("body", [b'{"expected_version":', b"\xff\xfe\x00"], ids=["json", "bytes"])
def test_a_malformed_body_is_answered_only_after_the_token(engine, body):
    keys = Keys()
    factory = make_sessionmaker(engine)
    _two_orgs(factory)
    client = _client(factory, keys)
    operations = [
        (method, re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path))
        for path, item in client.app.openapi()["paths"].items()
        for method, operation in item.items()
        if "requestBody" in operation
    ]
    assert {url.split("/")[1] for _, url in operations} == {"drafts", "extractions", "memories", "tasks"}

    def send(method, url, headers):
        headers = {**headers, "Content-Type": "application/json"}
        return client.request(method, url, headers=headers, content=body)

    for method, url in operations:
        for headers in ({}, bearer(aud="anon")):
            refused = send(method, url, headers)
            assert refused.status_code == 401, (method, url)
            assert refused.headers["www-authenticate"] == "Bearer"
        # A good token gets what FastAPI answers to such a body: 422 for bad JSON, 400 for bytes
        # that are not text.
        assert send(method, url, bearer()).status_code == (422 if body.startswith(b"{") else 400)

    keys.down, keys.now = True, keys.now + tokens.CACHE_S
    for method, url in operations:
        assert send(method, url, bearer()).status_code == 503, (method, url)


def test_the_token_is_checked_off_the_event_loop(engine):
    keys = Keys()
    on_loop = []

    def fetch(url):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return keys.fetch(url)

    client = _client(make_sessionmaker(engine), keys)
    verifier = tokens.TokenVerifier(SUPABASE, fetch=fetch)
    client.app.dependency_overrides[deps.get_verifier] = lambda: verifier
    client.post("/tasks", headers=bearer(), content=b"{")
    assert on_loop == [False]


@needs_postgres
def test_the_app_role_reads_its_own_membership_and_org_and_writes_neither(api):
    _, _, owner = api
    url = make_url(PG_URL).set(username="inbox_app", password="test-only-password")
    if owner.kw["bind"].dialect.name != "postgresql":
        pytest.skip("Postgres only")
    engine = create_engine(url)
    with make_sessionmaker(engine)() as s:
        assert s.scalars(select(Member.user_id)).all() == [] and s.scalars(select(Org.org_id)).all() == []
        bind_user(s, ANA)
        bind_org(s, "acme")
        for _ in range(2):  # again after a commit
            assert s.scalars(select(Member.user_id)).all() == [ANA]
            assert s.scalars(select(Org.org_id)).all() == ["acme"]
            s.commit()
        for statement in (
            "UPDATE members SET role = 'owner'",
            "DELETE FROM members",
            "INSERT INTO orgs VALUES ('mine', 'mine', now())",
        ):
            with pytest.raises(ProgrammingError, match="permission denied"):
                s.execute(text(statement))
            s.rollback()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT NULLIF(current_setting('app.user_id', true), '')")).scalar() is None
    engine.dispose()


# --- production start and the command line -------------------------------------------------------


def test_production_review_api_needs_supabase_and_the_demo_does_not(monkeypatch):
    monkeypatch.setattr("app.main.require_safe_role", lambda url: None)
    production = {"APP_ENV": "production", "DATABASE_URL": "postgresql://x/y"}
    with pytest.raises(RuntimeError, match="SUPABASE_URL"):
        with TestClient(create_app(Settings.from_env(production))):
            pass
    demo = {**production, "DEMO_MODE": "true", "DEMO_SECRET": "s" * 32}
    for env in (demo, {**production, "SUPABASE_URL": SUPABASE}):
        with TestClient(create_app(Settings.from_env(env))) as client:
            assert client.get("/health").status_code == 200


@pytest.mark.parametrize(
    "url",
    ["http://x.supabase.co", "x.supabase.co", "https://x.co/path", "https://u:p@x.co", "https://x.co?a=1"],
)
def test_supabase_url_must_be_a_plain_https_address(url):
    with pytest.raises(ValueError, match="SUPABASE_URL"):
        Settings.from_env({"SUPABASE_URL": url})


def test_create_org_is_safe_to_run_twice_and_never_moves_a_user(tmp_path, monkeypatch, capsys):
    from alembic import command

    from tests.test_migrations import _config

    url = f"sqlite:///{tmp_path / 's3ntinel.db'}"
    command.upgrade(_config(url), "head")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", url)
    args = ["--org", "acme", "--user-id", str(ANA)]
    create_org.main(args)
    create_org.main(args)
    for other in (["--org", "globex", "--user-id", str(ANA)], [*args, "--role", "reviewer"]):
        with pytest.raises(SystemExit, match="nothing changed"):
            create_org.main(other)
    engine = create_engine(url)
    with make_sessionmaker(engine)() as s:
        assert s.execute(select(func.count()).select_from(Member)).scalar_one() == 1
        rows = s.scalars(select(AuditLog).order_by(AuditLog.action)).all()
        assert [(r.action, r.org_id) for r in rows] == [("org.create", "acme"), ("org.member_add", "acme")]
        assert rows[1].payload["user_id"] == str(ANA) and rows[1].payload["role"] == "owner"
    with pytest.raises(Exception, match="0013: 1 members"):
        command.downgrade(_config(url), "0012")
    engine.dispose()
    out = capsys.readouterr()
    assert "member added" in out.out and "nothing changed" in out.out and "s3ntinel" not in out.out + out.err


@pytest.mark.parametrize("org", ["demo-shared", str(uuid.uuid4()), "Bad Org"])
def test_create_org_refuses_public_and_malformed_org_ids(session, org):
    with pytest.raises(orgs.Refused):
        orgs.add_member(session, org_id=org, name="", user_id=ANA, role="owner")


def test_create_org_needs_the_owner_url(monkeypatch):
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="MIGRATION_DATABASE_URL"):
        create_org.main(["--org", "acme", "--user-id", str(ANA)])
