"""What the app asks of an accounting program (task 2.14, ADR 0048). Pure.

A provider finds or creates a customer, creates an invoice, and looks for an invoice that an earlier
try may have made. Only its own module knows the program's names and rules. Everything that can go
wrong is an `AccountingProblem` with a code from a fixed list: never an answer's text, a token or a
value of the document.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol


class SyncError(StrEnum):
    """The only words about a problem that are stored, logged or shown."""

    # No clear answer, or one that may be another next time.
    TIMEOUT = "timeout"
    CONNECT_FAILED = "connect_failed"
    NETWORK_ERROR = "network_error"
    SERVER_ERROR = "server_error"
    RATE_LIMITED = "rate_limited"
    REDIRECTED = "redirected"
    INVALID_ANSWER = "invalid_answer"
    REPEATED_REQUEST = "repeated_request"  # the program says it has seen this request
    UNEXPECTED = "unexpected"
    WORKER_STOPPED = "worker_stopped"  # the claim ran out
    # A person must do something about this invoice.
    REFUSED = "refused"
    CUSTOMER_NAME_TAKEN = "customer_name_taken"
    SEVERAL_CUSTOMERS = "several_customers"
    CUSTOMER_CURRENCY = "customer_currency"
    NAME_NOT_SUPPORTED = "name_not_supported"
    NUMBER_TAKEN = "number_taken"
    NUMBER_NOT_SUPPORTED = "number_not_supported"
    CURRENCY_NOT_ENABLED = "currency_not_enabled"
    COMPANY_NOT_SUPPORTED = "company_not_supported"
    ITEM_MISSING = "item_missing"
    BOOKS_CLOSED = "books_closed"
    LOOKUP_UNCLEAR = "lookup_unclear"
    # The connection itself: no invoice can go out until a person has renewed it.
    NOT_CONNECTED = "not_connected"
    CONNECTION_ENDED = "connection_ended"
    CLIENT_REFUSED = "client_refused"
    NOT_ALLOWED = "not_allowed"


class Then(StrEnum):
    RETRY = "retry"  # later; it uses up an attempt
    STOP = "stop"  # this job ends as failed
    PAUSE = "pause"  # every job waits, and no attempt is used up


class AccountingProblem(Exception):
    """`refused`: the program clearly said no to a create, so that request made nothing."""

    def __init__(
        self,
        error: SyncError,
        then: Then = Then.RETRY,
        *,
        http_status: int | None = None,
        wait_s: float = 0.0,
        refused: bool = False,
    ) -> None:
        super().__init__(error.value)
        self.error = error
        self.then = then
        self.http_status = http_status
        self.wait_s = wait_s  # how long to leave the program alone, for every job
        self.refused = refused


@dataclass(frozen=True)
class NewInvoice:
    """What a person confirmed. The id is ours, and the same on every try."""

    id: uuid.UUID
    round: int  # goes up when a create was clearly refused, and only then
    customer_name: str = field(repr=False)
    number: str | None = field(repr=False)
    issue_date: date | None = field(repr=False)
    due_date: date | None = field(repr=False)
    total: Decimal = field(repr=False)
    currency: str = field(repr=False)


@dataclass(frozen=True)
class Receipt:
    """The invoice as the accounting program has it."""

    external_id: str = field(repr=False)
    number: str | None = field(repr=False)
    total: Decimal = field(repr=False)


class AccountingProvider(Protocol):
    """Every method raises `AccountingProblem`, and nothing else but a crash."""

    def ready(self) -> None:
        """Returns if there is a connection to work with."""

    def customer(self, invoice: NewInvoice) -> str:
        """The id of the customer with exactly this name, made now if there is none. An existing
        customer is never changed."""

    def find_invoice(self, invoice: NewInvoice, customer_id: str, since: datetime) -> Receipt | None:
        """What an earlier try for the same `invoice.id` made, if it made anything."""

    def create_invoice(self, invoice: NewInvoice, customer_id: str) -> Receipt:
        """Repeating it with the same id and round makes no second invoice."""
