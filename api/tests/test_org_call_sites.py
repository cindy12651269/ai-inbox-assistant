"""Every entry point binds its org before it writes (task 2.2, ADR 0025).

Triggers on a real Postgres refuse any insert, update or delete of an org's row unless the
transaction's `app.org_id` names that org. That is what the policies of the next step will require
of writes, so a call site that forgets to bind fails here.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api import demo as api
from app.api import deps
from app.cli import backfill_rfc_ids, extract, kb, reconcile_sends, seed_demo, triage
from app.cli.eval_retrieval import prepare_knowledge_base, search_case
from app.config import Settings
from app.db.base import Base
from app.db.models import Task
from app.db.org import bind_org
from app.db.session import make_sessionmaker
from app.domain.eval_cases import KbPassage, RetrievalCase
from app.llm.embeddings import make_embedder
from app.main import create_app
from app.ocr.tesseract import TesseractBackend
from app.services import demo, demo_app
from tests.pg import URL, drop_everything, empty_database, needs_postgres

pytestmark = needs_postgres

GUARD = """
CREATE OR REPLACE FUNCTION org_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bound text := NULLIF(current_setting('app.org_id', true), '');
BEGIN
    IF TG_OP <> 'DELETE' AND NEW.org_id IS NOT NULL AND NEW.org_id IS DISTINCT FROM bound THEN
        RAISE EXCEPTION 'org guard: % on %', TG_OP, TG_TABLE_NAME;
    END IF;
    IF TG_OP <> 'INSERT' AND OLD.org_id IS NOT NULL AND OLD.org_id IS DISTINCT FROM bound THEN
        RAISE EXCEPTION 'org guard: % on %', TG_OP, TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$
"""
EMAIL = {"subject": "Quote for cleaning", "body": "Please send a quote for a weekly office clean."}


@pytest.fixture
def engine():
    engine = empty_database()
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text(GUARD))
        for name, table in Base.metadata.tables.items():
            # The registry is global; only the owner writes orgs and members.
            if "org_id" in table.columns and name not in ("demo_sessions", "orgs", "members"):
                conn.execute(
                    text(
                        f"CREATE TRIGGER org_guard BEFORE INSERT OR UPDATE OR DELETE ON {name}"
                        " FOR EACH ROW EXECUTE FUNCTION org_guard()"
                    )
                )
    yield engine
    drop_everything(engine)
    engine.dispose()


def _count(engine, table: str, org: str) -> int:
    with engine.connect() as conn:
        query = text(f"SELECT count(*) FROM {table} WHERE org_id = :org")
        return conn.execute(query, {"org": org}).scalar_one()


def test_the_guard_refuses_an_unbound_and_a_wrong_org(engine):
    factory = make_sessionmaker(engine)
    for org in (None, "globex"):
        with factory() as session, pytest.raises(Exception, match="org guard"):
            if org:
                bind_org(session, org)
            session.add(Task(org_id="acme", kind="todo", title="t", created_by="r"))
            session.commit()


def run_demo(engine, url: str, monkeypatch) -> str:
    """The public demo from seeding to the expiry of its visitor, connected as `url`. Returns the
    visitor's org."""
    settings = Settings.from_env(
        {"DEMO_MODE": "true", "DEMO_SECRET": "s" * 32, "DEMO_PROXY_HOPS": "1", "DATABASE_URL": url}
    )
    factory = make_sessionmaker(engine)
    with factory() as session:  # what app.cli.seed_public_demo does
        demo_app.seed_shared(session, make_embedder(settings), TesseractBackend(psm=settings.tesseract_psm))
    monkeypatch.setattr(deps, "_factory", lambda url: factory)
    monkeypatch.setattr(api, "_factory", lambda url: factory)
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    api._deps.cache_clear()
    app = create_app(settings)
    app.dependency_overrides = {deps.get_settings: lambda: settings}
    client = TestClient(app, base_url="https://testserver", headers={"X-Forwarded-For": "203.0.113.1"})

    assert client.get("/demo/state").json()["extractions"]  # the shared samples, with no session
    mine = client.post("/demo/start", json={}).json()["extractions"][0]
    monkeypatch.setattr(api, "MAX_DOWNLOADS", 2)  # counted from the audit rows of this org
    codes = [client.get(f"/demo/extractions/{mine['id']}/document").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    response = client.post("/demo/emails", json=EMAIL)
    assert response.status_code == 200
    draft = response.json()["emails"][0]["draft"]
    assert draft["cited_passages"]  # retrieval opened its own session for the shared org
    approved = client.post(
        f"/demo/drafts/{draft['id']}/approve",
        json={"expected_version": draft["version"], "acknowledged_flags": draft["guardrail_flags"]},
    )
    assert approved.status_code == 200
    assert client.get("/demo/state").json()["audit"]

    org_id = client.cookies[api.COOKIE].partition(".")[0]
    with engine.begin() as conn:  # the database decides too whether a session is over
        conn.execute(text("UPDATE demo_sessions SET expires_at = now() - interval '2 days'"))
    with factory() as session:
        assert demo.purge_expired(session, now=deps.get_clock()()) == 1
    api._deps.cache_clear()
    return org_id


def run_command_line_tools(engine, url: str, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("DEFAULT_ORG_ID", "acme")
    seed_demo.main([])
    triage.main([])
    extract.main([])
    reconcile_sends.main([])
    backfill_rfc_ids.main([])
    note = tmp_path / "hours.md"
    note.write_text("We are open on weekdays.")
    kb.main(["ingest", str(note)])
    kb.main(["search", "open weekdays"])
    kb.main(["delete", "hours.md"])
    for table in ("messages", "drafts", "contacts", "extractions", "kb_chunks", "audit_log"):
        assert _count(engine, table, "acme") > 0, table


def test_the_public_demo_from_seed_to_expiry(engine, monkeypatch):
    run_demo(engine, URL, monkeypatch)


def test_the_command_line_tools(engine, monkeypatch, tmp_path):
    run_command_line_tools(engine, URL, monkeypatch, tmp_path)


def test_the_eval_knowledge_base(engine):
    factory = make_sessionmaker(engine)
    embedder = make_embedder(Settings.from_env({}))
    prepare_knowledge_base(factory, embedder, [KbPassage(id="p1", text="We are open on weekdays.")])
    case = RetrievalCase(
        id="c1", subject="Hours", body="Are you open on weekdays?", kind="paraphrase", gold=("p1",)
    )
    search_case(factory, embedder, case, [embedder.min_similarity])
    prepare_knowledge_base(factory, embedder, [])  # deletes what is stored
