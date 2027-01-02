"""Emails to our own signed-in members: an invoice notice and a daily digest (task 2.15, ADR 0045). Pure.

An email is made from a kind, counts and this site's address. There is no parameter for a name, a
subject, a title or any other text, so nothing a customer wrote can get into one.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum

TOTAL_TIMEOUT_S = 10.0  # for one attempt, from the name lookup to the answer
LEASE = timedelta(minutes=2)  # a claim this old was left by a crash
# The pause after each failed attempt: 5 attempts in about 5 hours. All of them fall within the 24
# hours for which Resend remembers an idempotency key, unless a used-up quota adds a wait.
RETRY_AFTER = (timedelta(minutes=1), timedelta(minutes=10), timedelta(hours=1), timedelta(hours=4))
MAX_ATTEMPTS = len(RETRY_AFTER) + 1
INVOICE_EXPIRES_AFTER = timedelta(days=3)  # older news about a payment is no help

# Resend's free plan: 100 emails per UTC calendar day, for the whole account. The sign-in links that
# Supabase sends use the same account, so some are left for them.
FREE_DAILY_LIMIT = 100
LEFT_FOR_SIGN_IN = 20
DAILY_BUDGET = FREE_DAILY_LIMIT - LEFT_FOR_SIGN_IN
MIN_GAP_S = 0.2  # between two requests: half of the 10 a second that the account may make

SETTINGS_PATH = "/notices"
MAX_ADDRESS = 254
_ADDRESS = re.compile(r"[^\s@<>\",;:\\()\[\]]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_SENDER = re.compile(r"(?:[^<>\"@\r\n]{1,100} )?<([^<>]+)>")


class NoticeKind(StrEnum):
    """What a member turns on or off."""

    INVOICE = "invoice"
    DIGEST = "digest"


class NoticeType(StrEnum):
    """What one email is."""

    INVOICE_PAID = "invoice_paid"
    INVOICE_FAILED = "invoice_failed"
    DIGEST = "digest"

    @property
    def kind(self) -> NoticeKind:
        return NoticeKind.DIGEST if self is NoticeType.DIGEST else NoticeKind.INVOICE


class NoticeState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"  # claimed by a worker
    SENT = "sent"  # Resend accepted it
    UNKNOWN = "unknown"  # an attempt without an answer had reached Resend: never tried again
    FAILED = "failed"  # no attempt is left
    CANCELLED = "cancelled"


class NoticeError(StrEnum):
    """Why an attempt did not work. The only words about an error that are stored or logged."""

    TIMEOUT = "timeout"
    CONNECT_FAILED = "connect_failed"
    NETWORK_ERROR = "network_error"
    UNEXPECTED = "unexpected"
    WORKER_STOPPED = "worker_stopped"  # the claim ran out: the email may have left
    QUOTA = "quota"  # the account's daily or monthly limit
    SENT_BEFORE = "sent_before"  # the key was used with another body: an earlier attempt arrived


class CancelReason(StrEnum):
    TURNED_OFF = "turned_off"
    NOT_A_MEMBER = "not_a_member"
    NOT_AN_OWNER = "not_an_owner"
    NOTHING_TO_REPORT = "nothing_to_report"
    EXPIRED = "expired"


@dataclass(frozen=True)
class NoticeResult:
    """What one attempt gave. `http_status` is set if Resend answered."""

    http_status: int | None = None
    error: NoticeError | None = None
    retry_after_s: float = 0.0
    used_today: int | None = None  # by the whole account, as Resend counts it

    @property
    def accepted(self) -> bool:
        return self.error is None and self.http_status is not None and 200 <= self.http_status <= 299


@dataclass(frozen=True)
class DigestCounts:
    drafts: int = 0
    extractions: int = 0
    tasks: int = 0
    failed_sends: int = 0

    @property
    def nothing(self) -> bool:
        return not (self.drafts or self.extractions or self.tasks or self.failed_sends)


@dataclass(frozen=True)
class Email:
    subject: str
    text: str
    html: str


def is_address(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_ADDRESS and _ADDRESS.fullmatch(value) is not None


def is_sender(value: str) -> bool:
    """`address` or `Name <address>`."""
    named = _SENDER.fullmatch(value)
    return is_address(named.group(1) if named else value)


def may_have(kind: NoticeKind, role: str) -> bool:
    return kind is not NoticeKind.INVOICE or role == "owner"


def retry_at(attempts: int, now: datetime, result: NoticeResult) -> datetime | None:
    """When to try again after `attempts` failed ones, or None: that was the last."""
    if attempts >= MAX_ATTEMPTS:
        return None
    wait = max(RETRY_AFTER[attempts - 1], timedelta(seconds=result.retry_after_s))
    if result.error is NoticeError.QUOTA:
        return max(now + wait, next_day(now))
    return now + wait


def next_day(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(), UTC)


def digest_day(now: datetime, hour: int) -> date | None:
    """The UTC day whose digest is to be queued now, or None outside the digest's hour."""
    utc = now.astimezone(UTC)
    return utc.date() if utc.hour == hour else None


def digest_key(day: date) -> str:
    return f"digest:{day.isoformat()}"


def invoice_key(notice: NoticeType, invoice_id: str, attempt: int) -> str:
    """One per invoice that is paid, and one per payment attempt that failed: Stripe may report the
    same thing in two events."""
    return f"{notice.value}:{invoice_id}" + (f":{attempt}" if notice is NoticeType.INVOICE_FAILED else "")


def _email(subject: str, intro: str, items: list[tuple[str, str]], why: str, off: tuple[str, str]) -> Email:
    """The one layout, as text and HTML: `items` and `off` are (words, address). Everything is escaped."""
    text = [
        intro,
        "",
        *(f"- {words}: {url}" for words, url in items),
        "",
        "--",
        why,
        f"{off[0]}: {off[1]}",
        "",
    ]

    def link(words: str, url: str) -> str:
        return f'<a href="{html.escape(url)}">{html.escape(words)}</a>'

    rows = "".join(f"<li>{link(words, url)}</li>" for words, url in items)
    page = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(subject)}</title></head><body>"
        f"<p>{html.escape(intro)}</p><ul>{rows}</ul>"
        f"<hr><p>{html.escape(why)} {link(*off)}</p></body></html>"
    )
    return Email(subject, "\n".join(text), page)


def _count(number: int, one: str, many: str) -> str:
    return f"{number:d} {one if number == 1 else many}"


def render(notice: NoticeType, base_url: str, counts: DigestCounts | None = None) -> Email:
    base = base_url.rstrip("/")
    off = ("Turn it off", base + SETTINGS_PATH)
    if notice is NoticeType.DIGEST:
        if counts is None or counts.nothing:
            raise ValueError("a digest needs something to report")
        lines = (
            (counts.drafts, "draft waits for review", "drafts wait for review", "/"),
            (counts.extractions, "extraction to check", "extractions to check", "/extractions"),
            (counts.tasks, "open task", "open tasks", "/tasks"),
            (counts.failed_sends, "reply was not sent", "replies were not sent", "/"),
        )
        return _email(
            "AI Inbox: your daily digest",
            "This is waiting in your AI Inbox:",
            [(_count(n, one, many), base + path) for n, one, many, path in lines if n],
            "You get this email because you turned on the daily digest in AI Inbox.",
            off,
        )
    why = "You get this email because you are an owner and turned on invoice notices in AI Inbox."
    billing = [("Open Billing", f"{base}/billing")]
    if notice is NoticeType.INVOICE_PAID:
        return _email(
            "AI Inbox: an invoice was paid",
            "Stripe reports that an invoice for your AI Inbox plan was paid."
            " (Stripe test mode: no real money.)",
            billing,
            why,
            off,
        )
    return _email(
        "AI Inbox: a payment failed",
        "Stripe reports that the payment of an invoice for your AI Inbox plan failed. Check the payment"
        " method under Billing. (Stripe test mode: no real money.)",
        billing,
        why,
        off,
    )
