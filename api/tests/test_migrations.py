"""The Alembic migration must build exactly the schema the models describe."""

from pathlib import Path

import pytest

pytest.importorskip("alembic")

from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from sqlalchemy import create_engine, inspect  # noqa: E402

from app.db import models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402

API_DIR = Path(__file__).resolve().parent.parent


def _config(url: str) -> Config:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def test_upgrade_matches_models_and_downgrades(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    cfg = _config(url)
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
    assert {"messages", "audit_log", "drafts"} <= set(inspect(engine).get_table_names())

    command.downgrade(cfg, "base")
    assert not {"messages", "audit_log", "drafts"} & set(inspect(engine).get_table_names())
    engine.dispose()
