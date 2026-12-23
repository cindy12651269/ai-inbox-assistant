"""Alembic environment. Reads the database URL from the process environment only.

Migrations need the owner of the tables: MIGRATION_DATABASE_URL, or DATABASE_URL when that is unset
(one role for everything). The app itself only ever reads DATABASE_URL (ADR 0025).
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.db import models  # noqa: F401  (registers tables on Base.metadata)
from app.db.base import Base
from app.db.session import database_url

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

url = config.get_main_option("sqlalchemy.url") or next(
    filter(None, (os.environ.get(n, "").strip() for n in ("MIGRATION_DATABASE_URL", "DATABASE_URL"))), None
)
if not url:
    raise RuntimeError("DATABASE_URL is not set")
url = database_url(url)
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))  # "%" is special in this file format

target_metadata = Base.metadata


def run_offline() -> None:
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
