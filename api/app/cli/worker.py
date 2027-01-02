"""Keep triaging one org's new messages, and with --fetch keep storing its mail (task 2.5, ADR 0029).
With --send-queued also send the replies that reviewers queued, when they are due (ADR 0035).
With --push-extractions also push validated extractions to the org's webhook (ADR 0042).
With --sync-crm also tell the org's CRM about approved replies (ADR 0046).
With --send-notices also email members the notices they turned on (ADR 0047).
With --sync-invoices also create confirmed invoices in the QuickBooks sandbox company (ADR 0048).

A model outage leaves messages waiting as `new`; they are processed when the model answers again.
Ctrl-C or SIGTERM stops it after the message or send in progress; a second one stops it at once.

Usage: python -m app.cli.worker [--org ORG_ID] [--fetch] [--send-queued] [--push-extractions]
       [--sync-crm] [--send-notices] [--sync-invoices] [--days N] [--poll S] [--fetch-every S]
"""

from __future__ import annotations

import argparse
import math
import signal
import time
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy.orm import Session, sessionmaker

from app.accounting.quickbooks import QuickBooks
from app.accounting.quickbooks_auth import TokenSource
from app.accounting.syncer import InvoiceSyncer
from app.cli.fetch import require_mailbox_setting
from app.cli.triage import deps_or_exit
from app.config import Settings
from app.crm.factory import make_crm
from app.crm.syncer import Syncer
from app.db.session import make_engine, make_sessionmaker
from app.domain.mail import MailProvider
from app.llm.factory import describe
from app.notices.client import ResendClient
from app.notices.sender import NoticeSender
from app.push.client import WebhookClient
from app.push.pusher import Pusher
from app.send.dispatch import Dispatcher
from app.send.providers import check_send_login, make_provider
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


def _dispatcher(settings: Settings, sessions: sessionmaker[Session], org_id: str) -> Dispatcher:
    """Everything a send needs, or exit now: a worker that cannot send must not look as if it does."""
    if settings.demo_mode:
        raise SystemExit("error: --send-queued is refused with DEMO_MODE=true: the demo sends nothing")
    try:
        provider = make_provider(settings, require_send=True)
        check_send_login(settings, provider)
    except RuntimeError as exc:  # our own words: no token, no send permission, no login
        raise SystemExit(f"error: --send-queued cannot send: {exc}") from None
    except Exception as exc:  # a library's: it could name the account
        raise SystemExit(
            f"error: --send-queued cannot send: the {settings.mail_provider} mailbox is not ready"
            f" ({type(exc).__name__})"
        ) from None
    return Dispatcher(sessions, provider, org_id=org_id, deadline_s=settings.send_deadline_s, log=_say)


def _pusher(settings: Settings, sessions: sessionmaker[Session], org_id: str) -> Pusher:
    if settings.demo_mode:
        raise SystemExit("error: --push-extractions is refused with DEMO_MODE=true: the demo sends nothing")
    if settings.extraction_webhook is None:
        raise SystemExit("error: --push-extractions needs the EXTRACTION_WEBHOOK_* settings")
    if not settings.pushes(org_id):
        raise SystemExit("error: --push-extractions: EXTRACTION_WEBHOOK_ORG_ID is another org than --org")
    return Pusher(sessions, WebhookClient(settings.extraction_webhook), org_id=org_id, log=_say)


def _syncer(settings: Settings, sessions: sessionmaker[Session], org_id: str) -> Syncer:
    if settings.demo_mode:
        raise SystemExit("error: --sync-crm is refused with DEMO_MODE=true: the demo syncs nothing")
    if settings.crm is None:
        raise SystemExit("error: --sync-crm needs the CRM_* settings")
    if not settings.syncs_crm(org_id):
        raise SystemExit("error: --sync-crm: CRM_ORG_ID is another org than --org")
    return Syncer(sessions, make_crm(settings.crm), org_id=org_id, link_base=settings.app_base_url, log=_say)


def _notice_sender(settings: Settings, sessions: sessionmaker[Session], org_id: str) -> NoticeSender:
    if settings.demo_mode:
        raise SystemExit("error: --send-notices is refused with DEMO_MODE=true: the demo sends nothing")
    notices = settings.notices
    if notices is None:
        raise SystemExit("error: --send-notices needs RESEND_API_KEY, NOTICE_FROM and DIGEST_HOUR_UTC")
    return NoticeSender(
        sessions,
        ResendClient(notices),
        org_id=org_id,
        base_url=notices.base_url,
        digest_hour=notices.digest_hour,
        log=_say,
    )


def _invoice_syncer(settings: Settings, sessions: sessionmaker[Session], org_id: str) -> InvoiceSyncer:
    """A connection that has ended is no reason not to start: the step waits for it."""
    if settings.demo_mode:
        raise SystemExit("error: --sync-invoices is refused with DEMO_MODE=true: the demo sends nothing")
    quickbooks = settings.quickbooks
    if quickbooks is None:
        raise SystemExit("error: --sync-invoices needs the QUICKBOOKS_* settings")
    if not settings.makes_invoices(org_id):
        raise SystemExit("error: --sync-invoices: QUICKBOOKS_ORG_ID is another org than --org")
    return InvoiceSyncer(
        sessions,
        QuickBooks(quickbooks, TokenSource(quickbooks)),
        org_id=org_id,
        renew="run python -m app.cli.quickbooks_auth",
        log=_say,
    )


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
    parser.add_argument(
        "--send-queued", action="store_true", help="also send the replies reviewers queued (real mail!)"
    )
    parser.add_argument(
        "--push-extractions", action="store_true", help="also push validated extractions to the webhook"
    )
    parser.add_argument("--sync-crm", action="store_true", help="also tell the CRM about approved replies")
    parser.add_argument(
        "--send-notices",
        action="store_true",
        help="also email members the notices they turned on (real mail!)",
    )
    parser.add_argument(
        "--sync-invoices",
        action="store_true",
        help="also create confirmed invoices in the QuickBooks sandbox company",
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
    dispatcher = _dispatcher(settings, factory, org_id) if args.send_queued else None
    pusher = _pusher(settings, factory, org_id) if args.push_extractions else None
    syncer = _syncer(settings, factory, org_id) if args.sync_crm else None
    notices = _notice_sender(settings, factory, org_id) if args.send_notices else None
    invoices = _invoice_syncer(settings, factory, org_id) if args.sync_invoices else None
    deps = deps_or_exit(settings, factory)
    try:
        worker = Worker(
            factory,
            deps,
            org_id=org_id,
            fetch=_mail_fetch(settings, org_id, args.days) if args.fetch else None,
            dispatch=dispatcher.tick if dispatcher else None,
            push=pusher.tick if pusher else None,
            crm=syncer.tick if syncer else None,
            notify=notices.tick if notices else None,
            account=invoices.tick if invoices else None,
            poll_s=args.poll,
            fetch_every_s=args.fetch_every,
            log=_say,
        )
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    stop = Stop()
    _stop_on_signals(stop)
    _say(describe(deps.llm, settings))
    sends = f"on mail={settings.mail_provider}" if dispatcher else "off"
    pushes = f"on host={settings.extraction_webhook.host}" if pusher else "off"
    _say(
        f"worker org={org_id} fetch={'on' if args.fetch else 'off'} send_queued={sends}"
        f" push_extractions={pushes} sync_crm={f'on crm={settings.crm.provider}' if syncer else 'off'}"
        f" send_notices={'on' if notices else 'off'}"
        f" sync_invoices={'on' if invoices else 'off'}"
    )
    worker.run(stop)
    _say("worker stopped")


if __name__ == "__main__":
    main()
