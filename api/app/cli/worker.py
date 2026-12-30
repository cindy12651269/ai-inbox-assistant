"""Keep triaging one org's new messages, and with --fetch keep storing its mail (task 2.5, ADR 0029).

A model outage leaves messages waiting as `new`; they are processed when the model answers again.
Ctrl-C or SIGTERM stops it after the message in progress; a second one stops it at once.

Usage: python -m app.cli.worker [--org ORG_ID] [--fetch] [--days N] [--poll S] [--fetch-every S]
"""

from __future__ import annotations

import argparse
import math
import signal
import time
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy.orm import Session

from app.cli.fetch import require_mailbox_setting
from app.cli.triage import deps_or_exit
from app.config import Settings
from app.db.session import make_engine, make_sessionmaker
from app.domain.mail import MailProvider
from app.llm.factory import describe
from app.send.providers import make_provider
from app.services.ingest import IngestResult, fetch_and_store
from app.services.worker import FETCH_EVERY_S, POLL_S, Fetch, Worker

_SLICE_S = 0.2
_say = partial(print, flush=True)  # seen at once, also when the output is a pipe or a log file


class Stop:
    """Set by a signal. Not a threading.Event: a handler that sets one can deadlock the thread
    it interrupted while that thread was waiting on it."""

    def __init__(self) -> None:
        self._set = False

    def set(self) -> None:
        self._set = True

    def is_set(self) -> bool:
        return self._set

    def wait(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        while not self._set and (left := until - time.monotonic()) > 0:
            time.sleep(min(left, _SLICE_S))


def _seconds(value: str) -> float:
    number = float(value)
    if not (math.isfinite(number) and number >= 1):
        raise argparse.ArgumentTypeError("must be at least 1 second")
    return number


def _mail_fetch(settings: Settings, org_id: str, days: int) -> Fetch:
    provider: MailProvider | None = None

    def fetch(session: Session) -> IngestResult:
        nonlocal provider
        if provider is None:  # here, so that a missing or expired token is a fetch error
            provider = make_provider(settings, require_send=False)
        since = datetime.now(UTC) - timedelta(days=days)
        return fetch_and_store(session, provider, org_id=org_id, since=since, quiet_if_unchanged=True)

    return fetch


def _stop_on_signals(stop: Stop) -> None:
    def handle(signum: int, _frame) -> None:
        stop.set()
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", default=None, help="org id (default: DEFAULT_ORG_ID)")
    parser.add_argument(
        "--fetch", action="store_true", help="also fetch and store mail from the MAIL_PROVIDER mailbox"
    )
    parser.add_argument("--days", type=int, default=7, help="with --fetch: messages from the last N days")
    parser.add_argument("--poll", type=_seconds, default=POLL_S, help="seconds between looks when idle")
    parser.add_argument("--fetch-every", type=_seconds, default=FETCH_EVERY_S, help="seconds between fetches")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    org_id = args.org or settings.default_org_id
    if args.fetch:
        require_mailbox_setting(settings)
    factory = make_sessionmaker(make_engine(settings.require_database_url()))
    deps = deps_or_exit(settings, factory)
    try:
        worker = Worker(
            factory,
            deps,
            org_id=org_id,
            fetch=_mail_fetch(settings, org_id, args.days) if args.fetch else None,
            poll_s=args.poll,
            fetch_every_s=args.fetch_every,
            log=_say,
        )
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    stop = Stop()
    _stop_on_signals(stop)
    _say(describe(deps.llm, settings))
    _say(f"worker org={org_id} fetch={'on' if args.fetch else 'off'}")
    worker.run(stop)
    _say("worker stopped")


if __name__ == "__main__":
    main()
