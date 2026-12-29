"""The hand test's cap step (docs/deploy.md): seeded messages, then triage with the offline models."""

from __future__ import annotations

import pytest

from app.cli.seed_cap import DEFAULT_COUNT, seed
from app.config import Settings
from app.db.models import Org
from app.db.org import bind_org
from app.domain.billing import FREE_CAP
from app.flow.defaults import default_deps
from app.services.triage import triage_new


class NoKnowledge:
    def search(self, *args, **kwargs):
        return []


def test_triage_stops_at_the_free_cap(app_db):
    _, owner = app_db
    with owner() as s:
        bind_org(s, "captest")
        s.add(Org(org_id="captest", name="Cap test"))
        s.commit()
    with owner() as s:
        org_id = seed(s, "Cap test", DEFAULT_COUNT)
    assert org_id == "captest"
    deps = default_deps(Settings.from_env({}), sessions=owner, kb=NoKnowledge())
    with owner() as s:
        bind_org(s, org_id)
        outcomes = [r.outcome for r in triage_new(s, deps, org_id=org_id)]
    assert len(outcomes) == DEFAULT_COUNT
    assert outcomes.count("capped") == DEFAULT_COUNT - FREE_CAP
    assert "failed" not in outcomes


def test_an_unknown_name_stops(app_db):
    with app_db[1]() as s, pytest.raises(SystemExit, match="0 organizations"):
        seed(s, "Nobody", 1)
