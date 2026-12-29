"""`python -m app.cli.worker` as a real process, on a SQLite file with the offline baseline."""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from app.db.base import Base
from app.db.models import Message
from app.db.session import make_sessionmaker

API_DIR = Path(__file__).resolve().parent.parent


def _read(stream, lines: queue.Queue) -> None:
    for line in stream:
        lines.put(line.strip())


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_worker_triages_and_stops_cleanly_on_a_signal(tmp_path, signum):
    url = f"sqlite+pysqlite:///{tmp_path / 'worker.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    factory = make_sessionmaker(engine)
    with factory() as session:
        session.add(
            Message(
                org_id="acme",
                provider="fake",
                provider_id="p-1",
                thread_id="t-1",
                sender="customer@example.com",
                subject="Order arrived damaged",
                body="My table arrived damaged.",
                received_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
        )
        session.commit()

    process = subprocess.Popen(
        [sys.executable, "-m", "app.cli.worker", "--org", "acme"],
        cwd=API_DIR,
        env={**os.environ, "DATABASE_URL": url},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=_read, args=(process.stdout, lines), daemon=True).start()
    try:
        seen = [lines.get(timeout=30)]
        while not seen[-1].startswith("message "):
            seen.append(lines.get(timeout=30))
        process.send_signal(signum)
        assert process.wait(timeout=15) == 0
        assert lines.get(timeout=5) == "worker stopped"
    finally:
        process.kill()
    with factory() as session:
        assert session.scalar(select(Message.triage_status)) == "drafted"
    engine.dispose()
