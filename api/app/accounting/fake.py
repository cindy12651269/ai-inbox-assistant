"""An accounting program in memory, for tests and for local work without an account."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime

from app.domain.accounting import AccountingProblem, NewInvoice, Receipt, SyncError, Then


class FakeAccounting:
    """`before` and `after` are called with the step's name, and may raise: `after` a create, that is
    an answer which got lost."""

    def __init__(self) -> None:
        self.customers: dict[str, str] = {}
        self.taken: set[str] = set()  # names that another kind of record has
        self.invoices: dict[uuid.UUID, tuple[Receipt, NewInvoice, str]] = {}
        self.calls: list[str] = []
        self.connected = True
        self.before: Callable[[str], None] = lambda step: None
        self.after: Callable[[str], None] = lambda step: None

    def ready(self) -> None:
        if not self.connected:
            raise AccountingProblem(SyncError.NOT_CONNECTED, Then.PAUSE)

    def customer(self, invoice: NewInvoice) -> str:
        self._step("customer")
        if invoice.customer_name in self.taken:
            raise AccountingProblem(SyncError.CUSTOMER_NAME_TAKEN, Then.STOP, refused=True)
        found = self.customers.setdefault(invoice.customer_name, f"c{len(self.customers) + 1}")
        self.after("customer")
        return found

    def find_invoice(self, invoice: NewInvoice, customer_id: str, since: datetime) -> Receipt | None:
        self._step("find_invoice")
        receipt, _, customer = self.invoices.get(invoice.id, (None, None, None))
        return receipt if customer == customer_id else None

    def create_invoice(self, invoice: NewInvoice, customer_id: str) -> Receipt:
        self._step("create_invoice")
        receipt = Receipt(f"i{len(self.invoices) + 1}", str(1000 + len(self.invoices) + 1), invoice.total)
        made = self.invoices.setdefault(invoice.id, (receipt, invoice, customer_id))
        self.after("create_invoice")
        return made[0]

    def _step(self, name: str) -> None:
        self.calls.append(name)
        self.before(name)
