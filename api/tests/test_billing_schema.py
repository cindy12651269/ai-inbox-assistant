"""Migration 0014 (task 2.3, ADR 0027) on a real Postgres: the function a new user's org is made
with, and the migration under an owner that row level security applies to."""

from __future__ import annotations

import secrets
import uuid

import pytest

pytest.importorskip("alembic")

from alembic import command  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import IntegrityError, ProgrammingError  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.domain.ids import is_safe_ref, is_valid_org_id  # noqa: E402
from tests.pg import URL, drop_everything, empty_database, needs_postgres  # noqa: E402
from tests.test_migrations import _config  # noqa: E402

pytestmark = needs_postgres

CREATE = text("SELECT public.create_own_org(:name)")
AS_USER = text("SELECT set_config('app.user_id', :user, true)")
OWNER_ROLE, OWNER_DB = "inbox_plain_owner", "inbox_plain_owner_test"


def _url(username: str, password: str, database: str | None = None) -> str:
    url = make_url(URL).set(username=username, password=password)
    return url.set(database=database or url.database).render_as_string(hide_password=False)


def _enable_app_role(engine) -> str:
    password = secrets.token_urlsafe(24)
    with engine.begin() as conn:
        conn.execute(text(f"ALTER ROLE inbox_app LOGIN PASSWORD '{password}'"))
    return password


def _drop_plain_owner(admin) -> None:
    with admin.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {OWNER_DB} WITH (FORCE)"))
        conn.execute(text(f"DROP ROLE IF EXISTS {OWNER_ROLE}"))


@pytest.fixture(params=["test server's owner", "owner without superuser or BYPASSRLS"])
def database(request):
    """(a superuser's engine, the migration's config and role, an engine as inbox_app)."""
    if request.param == "test server's owner":
        superuser = empty_database()
        cfg = _config(URL.replace("%", "%%"))
        command.upgrade(cfg, "head")
        app = create_engine(_url("inbox_app", _enable_app_role(superuser)), poolclass=NullPool)
        yield superuser, cfg, make_url(URL).username, app
        drop_everything(superuser)
        superuser.dispose()
        return
    # A database of its own, owned by a role that row level security applies to, as on a host.
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    _drop_plain_owner(admin)
    password = secrets.token_urlsafe(24)
    with admin.connect() as conn:
        conn.execute(
            text(f"CREATE ROLE {OWNER_ROLE} LOGIN CREATEROLE NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'")
        )
        conn.execute(text(f"CREATE DATABASE {OWNER_DB} OWNER {OWNER_ROLE}"))
    superuser = create_engine(_url(make_url(URL).username, make_url(URL).password, OWNER_DB))
    with superuser.begin() as conn:
        conn.execute(text("CREATE EXTENSION vector"))  # not the owner's to create
    cfg = _config(_url(OWNER_ROLE, password, OWNER_DB).replace("%", "%%"))
    command.upgrade(cfg, "head")
    app = create_engine(_url("inbox_app", _enable_app_role(admin), OWNER_DB), poolclass=NullPool)
    yield superuser, cfg, OWNER_ROLE, app
    superuser.dispose()
    _drop_plain_owner(admin)
    admin.dispose()


def _create(app, user: uuid.UUID | str | None, name: str | None) -> str:
    with app.begin() as conn:
        if user is not None:
            conn.execute(AS_USER, {"user": str(user)})
        return conn.execute(CREATE, {"name": name}).scalar_one()


def _counts(superuser) -> tuple[int, int]:
    with superuser.connect() as conn:
        return tuple(
            conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in ("orgs", "members")
        )


def test_a_signed_in_user_gets_a_new_org_and_owns_it(database):
    superuser, _, _, app = database
    user = uuid.uuid4()
    org_id = _create(app, user, "  Acme Cleaning  ")
    assert is_valid_org_id(org_id) and is_safe_ref(org_id) and not any(c.isdigit() for c in org_id)
    with superuser.connect() as conn:
        row = conn.execute(
            text("SELECT o.name, m.role, m.org_id FROM members m JOIN orgs o USING (org_id)")
        ).one()
    assert tuple(row) == ("Acme Cleaning", "owner", org_id)
    with app.begin() as conn:  # and the app sees it, as that user
        conn.execute(AS_USER, {"user": str(user)})
        assert conn.execute(text("SELECT org_id FROM members")).scalar_one() == org_id


@pytest.mark.parametrize("user", [None, ""])
def test_it_refuses_without_a_signed_in_user(database, user):
    superuser, _, _, app = database
    with pytest.raises(ProgrammingError, match="no signed-in user"):
        _create(app, user, "Acme")
    assert _counts(superuser) == (0, 0)


@pytest.mark.parametrize("name", [None, "", "   ", "\n\t", "x" * 201])
def test_it_checks_the_length_of_the_name(database, name):
    superuser, _, _, app = database
    with pytest.raises(IntegrityError, match="1 to 200 characters"):
        _create(app, uuid.uuid4(), name)
    assert _counts(superuser) == (0, 0)
    _create(app, uuid.uuid4(), "x" * 200)


def test_a_member_cannot_make_or_join_another_org(database):
    superuser, _, _, app = database
    user = uuid.uuid4()
    org_id = _create(app, user, "Acme")
    with pytest.raises(IntegrityError, match="pk_members"):
        _create(app, user, "Second")
    assert _counts(superuser) == (1, 1)  # the second org went with the refused membership
    for statement in (
        "INSERT INTO orgs (org_id, name, created_at) VALUES ('mine', 'm', now())",
        f"INSERT INTO members (user_id, org_id, role, created_at) VALUES"
        f" ('{uuid.uuid4()}', '{org_id}', 'owner', now())",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            with app.begin() as conn:
                conn.execute(text(statement))


def test_a_temporary_table_cannot_stand_in_for_a_real_one(database):
    superuser, _, _, app = database
    with app.begin() as conn:
        conn.execute(text("CREATE TEMP TABLE orgs (org_id text, name text, created_at timestamptz)"))
        conn.execute(AS_USER, {"user": str(uuid.uuid4())})
        conn.execute(CREATE, {"name": "Acme"})
        assert conn.execute(text("SELECT count(*) FROM pg_temp.orgs")).scalar_one() == 0
    assert _counts(superuser) == (1, 1)


def test_only_inbox_app_may_call_it_and_the_policies_name_the_migrations_role(database):
    superuser, _, owner, _ = database
    with superuser.connect() as conn:
        granted = conn.execute(
            text(
                "SELECT grantee::regrole::text FROM pg_proc, aclexplode(proacl)"
                " WHERE proname = 'create_own_org' AND grantee <> proowner"
            )
        ).scalars()
        assert list(granted) == ["inbox_app"]  # PUBLIC would show as "-"
        config = conn.execute(
            text("SELECT prosecdef, proconfig FROM pg_proc WHERE proname = 'create_own_org'")
        ).one()
        assert tuple(config) == (True, ["search_path=pg_catalog, pg_temp"])
        policies = conn.execute(
            text("SELECT tablename, roles::text[] FROM pg_policies WHERE policyname = 'owner_insert'")
        )
        assert sorted((t, list(r)) for t, r in policies) == [
            ("members", [owner]),
            ("orgs", [owner]),
        ]


@pytest.mark.parametrize("table", ["usage", "subscriptions"])
def test_the_downgrade_counts_rows_that_the_policies_hide_from_the_owner(database, table):
    superuser, cfg, _, app = database
    org_id = _create(app, uuid.uuid4(), "Acme")
    with superuser.begin() as conn:
        if table == "usage":
            conn.execute(
                text(
                    "INSERT INTO messages (id, org_id, provider, provider_id, thread_id, sender, subject,"
                    " body, received_at, source, created_at) VALUES (:m, :o, 'fake', 'p', 't', 's', 's', 'b',"
                    " now(), 'email', now())"
                ),
                {"m": (message := uuid.uuid4()), "o": org_id},
            )
            conn.execute(
                text("INSERT INTO usage VALUES (gen_random_uuid(), :o, :m, '2026-12', now())"),
                {"m": message, "o": org_id},
            )
        else:
            conn.execute(
                text("INSERT INTO subscriptions (org_id, created_at) VALUES (:o, now())"), {"o": org_id}
            )
    version = text("SELECT version_num FROM alembic_version")
    with superuser.connect() as conn:
        head = conn.execute(version).scalar_one()
    with pytest.raises(RuntimeError, match=f"cannot downgrade 0014: .*1 {table} rows"):
        command.downgrade(cfg, "0013")
    with superuser.connect() as conn:  # nothing changed, row level security included
        assert conn.execute(version).scalar_one() == head
        query = text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = :t")
        assert tuple(conn.execute(query, {"t": table}).one()) == (True, True)


def test_an_empty_downgrade_removes_it_all_and_upgrade_can_be_repeated(database):
    superuser, cfg, _, app = database
    command.downgrade(cfg, "0013")
    with superuser.connect() as conn:
        for query in (
            "SELECT count(*) FROM pg_proc WHERE proname = 'create_own_org'",
            "SELECT count(*) FROM pg_policies WHERE policyname = 'owner_insert'",
        ):
            assert conn.execute(text(query)).scalar_one() == 0, query
    command.upgrade(cfg, "head")
    _create(app, uuid.uuid4(), "Acme")
