"""Which extraction may become an invoice in the accounting program, and when to try again (task 2.14,
ADR 0048). Pure. Amounts are decimals, never floats."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from app.domain.extraction import CURRENCIES, DocType, ExtractionStatus

# A tuple, in the order of the CHECK in migration 0023. Never needs_review or rejected.
INVOICEABLE = (ExtractionStatus.VALIDATED, ExtractionStatus.APPROVED, ExtractionStatus.CORRECTED)

MAX_CUSTOMER_NAME = 500
MAX_TOTAL = Decimal("9999999999.99")
CENT = Decimal("0.01")

# A claim this old was left by a crash. A job makes several calls of at most 10 seconds each, and its
# claim is renewed right before the invoice is created.
LEASE = timedelta(minutes=5)
# The pause after each attempt that may be repeated: 7 attempts in about 24 hours.
RETRY_AFTER = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=15),
)
MAX_ATTEMPTS = len(RETRY_AFTER) + 1


class InvoiceState(StrEnum):
    PENDING = "pending"
    SENDING = "sending"  # claimed by a worker
    SYNCED = "synced"
    FAILED = "failed"  # an owner may try it again
    CANCELLED = "cancelled"  # the extraction changed first


class NotInvoiceable(StrEnum):
    """Why an extraction cannot become an invoice."""

    NOT_AN_INVOICE = "not_an_invoice"
    NOT_APPROVED = "not_approved"
    NO_TOTAL = "no_total"
    NO_CURRENCY = "no_currency"
    BAD_DATE = "bad_date"


@dataclass(frozen=True)
class Offer:
    """What a person is asked to confirm. They may change only the customer's name."""

    customer_name: str = field(repr=False)  # the document's vendor: who issued it, so to be checked
    number: str | None = field(repr=False)
    issue_date: date | None = field(repr=False)
    due_date: date | None = field(repr=False)
    total: Decimal = field(repr=False)
    currency: str = field(repr=False)


def amount(value: str | None) -> Decimal | None:
    """The exact amount, or None: not a number, not positive, too large, or finer than a cent."""
    try:
        number = Decimal((value or "").replace(",", ""))
    except InvalidOperation:
        return None
    if not number.is_finite() or not 0 < number <= MAX_TOTAL:
        return None
    cents = number.quantize(CENT)
    return cents if cents == number else None


def offer(status: str, doc_type: str, fields: Iterable[Mapping[str, Any]]) -> Offer | NotInvoiceable:
    if doc_type != DocType.INVOICE:
        return NotInvoiceable.NOT_AN_INVOICE
    if status not in INVOICEABLE:
        return NotInvoiceable.NOT_APPROVED
    values = {f["name"]: (f["value"] or "").strip() or None for f in fields}
    total, currency = amount(values.get("total")), values.get("currency")
    if total is None:
        return NotInvoiceable.NO_TOTAL
    if currency not in CURRENCIES:
        return NotInvoiceable.NO_CURRENCY
    try:
        issued, due = (
            date.fromisoformat(values[name]) if values.get(name) else None
            for name in ("issue_date", "due_date")
        )
    except ValueError:
        return NotInvoiceable.BAD_DATE
    return Offer(
        customer_name=_one_line(values.get("vendor") or ""),
        number=values.get("document_number"),
        issue_date=issued,
        due_date=due,
        total=total,
        currency=currency,
    )


def _one_line(name: str) -> str:
    return " ".join(unicodedata.normalize("NFC", name).split())


def customer_name(value: str) -> str:
    """The name as it is sent and compared. ValueError, which never quotes it, if it is not usable."""
    name = _one_line(value)
    if not name:
        raise ValueError("the customer name is empty")
    if len(name) > MAX_CUSTOMER_NAME:
        raise ValueError(f"the customer name must have at most {MAX_CUSTOMER_NAME} characters")
    if ":" in name or any(unicodedata.category(c).startswith("C") for c in name):
        raise ValueError("the customer name must not contain a colon or a control character")
    return name


def retry_at(attempts: int, now: datetime, wait_s: float = 0.0) -> datetime | None:
    """When to try again after `attempts` failed ones, or None: that was the last."""
    if attempts >= MAX_ATTEMPTS:
        return None
    return now + max(RETRY_AFTER[attempts - 1], timedelta(seconds=wait_s))
