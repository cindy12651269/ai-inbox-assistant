"""QuickBooks Online, sandbox companies only (ADR 0048). The only module that knows its names.

What Intuit's documentation says, and this relies on (read on 2027-01-02):
- `requestid`, at most 50 characters: a create repeated with the same one gives the first answer
  again and makes nothing. How long Intuit remembers it is not said, so `find_invoice` looks first.
- A 200 answer may hold a `Fault`. 401 is an access token that ended, 403 a missing permission, 429
  asks for a pause of 60 seconds.
- A query ignores upper and lower case, so the exact name is compared here. A display name is unique
  among all customers, vendors and employees together.
- Without multicurrency, a company has only its home currency. Without custom transaction numbers, an
  invoice must be sent without a number, and QuickBooks gives it one.
- In the US a line's tax code is TAX or NON. Other countries need the company's own codes, so only US
  companies are supported. The one line is the document's total with NON: no tax is added to it.
- QuickBooks emails an invoice by itself only if it can be paid by card or bank transfer and the
  customer has an address. Both are switched off, and no address is ever sent.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.accounting.http import OVER_HTTP, TIMEOUT_S, Answer, Transport, exchange, limited
from app.accounting.quickbooks_auth import TokenSource
from app.config import QuickBooksSettings
from app.domain.accounting import AccountingProblem, NewInvoice, Receipt, SyncError, Then

SANDBOX_URL = "https://sandbox-quickbooks.api.intuit.com"
MINOR_VERSION = "75"
US = ("US", "USA")
ITEM_NAME = "Services"  # a new company has it
NO_TAX = "NON"
MAX_NUMBER = 21
MAX_ROWS = 1000  # of one query
RATE_LIMIT_WAIT_S = 60.0
COMPANY_FOR_S = 300.0  # how long the company's settings are kept
CLOCKS_APART = timedelta(days=1)

_RETRY, _STOP, _PAUSE = Then.RETRY, Then.STOP, Then.PAUSE
# Intuit's error codes that say something a person or the next step can use.
_FAULTS: dict[str, tuple[SyncError, Then]] = {
    "600": (SyncError.REPEATED_REQUEST, _RETRY),
    "3100": (SyncError.NOT_ALLOWED, _PAUSE),
    "3200": (SyncError.CONNECTION_ENDED, _PAUSE),
    "5020": (SyncError.NOT_ALLOWED, _PAUSE),
    "6140": (SyncError.NUMBER_TAKEN, _STOP),
    "6190": (SyncError.NOT_ALLOWED, _PAUSE),  # the company's subscription or trial
    "6200": (SyncError.BOOKS_CLOSED, _STOP),
    "6210": (SyncError.BOOKS_CLOSED, _STOP),
    "6240": (SyncError.CUSTOMER_NAME_TAKEN, _STOP),
    "10000": (SyncError.SERVER_ERROR, _RETRY),
}


@dataclass(frozen=True)
class _Company:
    home_currency: str
    multicurrency: bool
    own_numbers: bool  # we choose the invoice's number


class QuickBooks:
    def __init__(
        self,
        settings: QuickBooksSettings,
        tokens: TokenSource,
        *,
        url: str = SANDBOX_URL,
        timeout_s: float = TIMEOUT_S,
        transport: Transport = OVER_HTTP,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._company_id = settings.company_id
        self._tokens = tokens
        self._url = url
        self._timeout_s = timeout_s
        self._transport = transport
        self._clock = clock
        self._company: tuple[float, _Company] | None = None
        self._doubtful = False  # the last call ended the connection

    def __repr__(self) -> str:
        return "QuickBooks(<hidden>)"

    # --- the provider's methods ---

    def ready(self) -> None:
        self._tokens.access_token()
        if self._doubtful:  # ask before a job is claimed, not with it
            self._get(f"companyinfo/{self._company_id}")
            self._doubtful = False

    def customer(self, invoice: NewInvoice) -> str:
        company = self._settings_for(invoice.currency)
        name = invoice.customer_name
        try:
            name.encode("latin-1")  # all that a US company can store
        except UnicodeEncodeError:
            raise AccountingProblem(SyncError.NAME_NOT_SUPPORTED, _STOP) from None
        found, like_it = self._customer_named(name)
        if found is None and like_it:  # only upper and lower case differ: QuickBooks takes no second one
            raise AccountingProblem(SyncError.CUSTOMER_NAME_TAKEN, _STOP)
        if found is None:
            body: dict[str, Any] = {"DisplayName": name}
            if company.multicurrency:
                body["CurrencyRef"] = {"value": invoice.currency}
            digest = hashlib.sha256(name.encode()).hexdigest()[:8]
            request_id = f"{invoice.id.hex}-c{invoice.round}-{digest}"
            try:
                found = self._create("customer", body, request_id).get("Customer")
            except AccountingProblem as problem:
                if problem.error is not SyncError.CUSTOMER_NAME_TAKEN:
                    raise
                found, _ = self._customer_named(name)  # another worker may have just made it
                if found is None:
                    raise
        if company.multicurrency and _ref(found, "CurrencyRef") != invoice.currency:
            raise AccountingProblem(SyncError.CUSTOMER_CURRENCY, _STOP)
        return _id(found)

    def find_invoice(self, invoice: NewInvoice, customer_id: str, since: datetime) -> Receipt | None:
        start = (since.astimezone(UTC) - CLOCKS_APART).strftime("%Y-%m-%dT%H:%M:%SZ")
        where = f"CustomerRef = {_quoted(customer_id)} AND MetaData.CreateTime >= {_quoted(start)}"
        rows = self._query("Invoice", where)
        for row in rows:
            if _marker(invoice.id) in str(row.get("PrivateNote")):
                return _receipt(row)
        if len(rows) >= MAX_ROWS:  # it may be among those that were not given
            raise AccountingProblem(SyncError.LOOKUP_UNCLEAR, _STOP)
        return None

    def create_invoice(self, invoice: NewInvoice, customer_id: str) -> Receipt:
        company = self._settings_for(invoice.currency)
        body: dict[str, Any] = {
            "CustomerRef": {"value": customer_id},
            "Line": [
                {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": invoice.total,
                    "SalesItemLineDetail": {
                        "ItemRef": {"value": self._item()},
                        "TaxCodeRef": {"value": NO_TAX},
                    },
                }
            ],
            "PrivateNote": _marker(invoice.id),  # the number too: QuickBooks may give its own
            "AllowOnlineCreditCardPayment": False,
            "AllowOnlineACHPayment": False,
            "EmailStatus": "NotSet",
        }
        if invoice.number and invoice.number.isascii():
            body["PrivateNote"] += f", document number {invoice.number}"
        if invoice.issue_date:
            body["TxnDate"] = invoice.issue_date.isoformat()
        if invoice.due_date:
            body["DueDate"] = invoice.due_date.isoformat()
        if company.multicurrency:
            body["CurrencyRef"] = {"value": invoice.currency}
        if company.own_numbers and invoice.number:
            if len(invoice.number) > MAX_NUMBER or not invoice.number.isascii():
                raise AccountingProblem(SyncError.NUMBER_NOT_SUPPORTED, _STOP)
            body["DocNumber"] = invoice.number
        made = self._create("invoice", body, f"{invoice.id.hex}-i{invoice.round}").get("Invoice")
        return _receipt(made)

    # --- what they are made of ---

    def _settings_for(self, currency: str) -> _Company:
        if self._company is None or self._clock() - self._company[0] > COMPANY_FOR_S:
            self._company = (self._clock(), self._read_company())
        company = self._company[1]
        if not company.multicurrency and currency != company.home_currency:
            raise AccountingProblem(SyncError.CURRENCY_NOT_ENABLED, _STOP)
        return company

    def _read_company(self) -> _Company:
        info = _object(self._get(f"companyinfo/{self._company_id}"), "CompanyInfo")
        if str(info.get("Country")).upper() not in US:
            raise AccountingProblem(SyncError.COMPANY_NOT_SUPPORTED, _STOP)
        preferences = _object(self._get("preferences"), "Preferences")
        currency = _object(preferences, "CurrencyPrefs")
        home = _ref(currency, "HomeCurrency")
        if home is None:
            raise AccountingProblem(SyncError.INVALID_ANSWER)
        forms = preferences.get("SalesFormsPrefs")
        forms = forms if isinstance(forms, dict) else {}
        # Intuit's text says CustomTxnNumber, and its example CustomTxnNumbers.
        own = forms.get("CustomTxnNumbers", forms.get("CustomTxnNumber"))
        return _Company(home, currency.get("MultiCurrencyEnabled") is True, own is True)

    def _customer_named(self, name: str) -> tuple[dict[str, Any] | None, bool]:
        """(the customer with exactly this name, whether any was found that differs in case only)."""
        rows = self._query("Customer", f"DisplayName = {_quoted(name)}")
        exact = [row for row in rows if row.get("DisplayName") == name]
        if len(exact) > 1:
            raise AccountingProblem(SyncError.SEVERAL_CUSTOMERS, _STOP)
        return (exact[0] if exact else None), bool(rows)

    def _item(self) -> str:
        rows = self._query("Item", f"Name = {_quoted(ITEM_NAME)}")
        for row in rows:
            if row.get("Name") == ITEM_NAME and row.get("Type") == "Service":
                return _id(row)
        raise AccountingProblem(SyncError.ITEM_MISSING, _STOP)

    def _query(self, entity: str, where: str) -> list[dict[str, Any]]:
        query = f"SELECT * FROM {entity} WHERE {where} MAXRESULTS {MAX_ROWS}"
        answer = _object(self._get("query", query=query), "QueryResponse")
        rows = answer.get(entity, [])  # left out if nothing matches
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise AccountingProblem(SyncError.INVALID_ANSWER)
        return rows

    def _get(self, resource: str, **params: str) -> dict[str, Any]:
        return self._call("GET", resource, params, None)

    def _create(self, resource: str, body: dict[str, Any], request_id: str) -> dict[str, Any]:
        return self._call("POST", resource, {"requestid": request_id}, body)

    def _call(
        self, method: str, resource: str, params: dict[str, str], body: dict[str, Any] | None
    ) -> dict[str, Any]:
        token = self._tokens.access_token()
        answer = self._exchange(method, resource, params, body, token)
        if answer.status == 401:  # it ended early: one refresh, and once more
            token = self._tokens.access_token(refused=token)
            answer = self._exchange(method, resource, params, body, token)
        problem = _problem(answer, creating=body is not None)
        if problem is None:
            return answer.data or {}
        self._doubtful = self._doubtful or problem.then is _PAUSE
        raise problem

    def _exchange(
        self, method: str, resource: str, params: dict[str, str], body: dict[str, Any] | None, token: str
    ) -> Answer:
        return limited(
            lambda: exchange(
                method,
                f"{self._url}/v3/company/{self._company_id}/{resource}",
                params={**params, "minorversion": MINOR_VERSION},
                headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
                content=None if body is None else exact_json(body),
                timeout_s=self._timeout_s,
                transport=self._transport,
            ),
            self._timeout_s,
            f"{method} {uuid.uuid4()}",
        )


def exact_json(body: dict[str, Any]) -> bytes:
    """JSON in which a Decimal is a number with exactly its digits. `json` alone would need a float."""
    amounts: dict[str, str] = {}

    def keep(value: Any) -> str:
        if not isinstance(value, Decimal):
            raise TypeError(type(value).__name__)
        mark = uuid.uuid4().hex
        amounts[f'"{mark}"'] = format(value, "f")
        return mark

    text = json.dumps(body, default=keep)
    for mark, digits in amounts.items():
        text = text.replace(mark, digits)
    return text.encode()


def _problem(answer: Answer, *, creating: bool) -> AccountingProblem | None:
    """What is wrong with an answer. Only a clear no to a create counts as `refused`."""
    status = answer.status
    codes = _fault_codes(answer.data)
    if status == 200 and codes is None:
        return None if answer.data else AccountingProblem(SyncError.INVALID_ANSWER, http_status=status)
    if status == 401:
        return AccountingProblem(SyncError.CONNECTION_ENDED, _PAUSE, http_status=status)
    if status == 403:
        return AccountingProblem(SyncError.NOT_ALLOWED, _PAUSE, http_status=status)
    if status == 429:
        return AccountingProblem(SyncError.RATE_LIMITED, http_status=status, wait_s=RATE_LIMIT_WAIT_S)
    if 300 <= status <= 399:
        return AccountingProblem(SyncError.REDIRECTED, http_status=status)
    if status >= 500 or status == 408:
        return AccountingProblem(SyncError.SERVER_ERROR, http_status=status)
    known = [_FAULTS[code] for code in codes or () if code in _FAULTS]
    error, then = known[0] if known else (SyncError.REFUSED, _STOP)
    if status < 300 and not codes:  # neither an answer nor a refusal that can be read
        error, then = SyncError.INVALID_ANSWER, _RETRY
    return AccountingProblem(error, then, http_status=status, refused=creating and then is _STOP)


def _fault_codes(data: dict[str, Any] | None) -> list[str] | None:
    """The codes of a Fault, or None if the answer holds none."""
    data = data or {}
    inner = data.get("QueryResponse")
    fault = data.get("Fault") or data.get("fault")
    if fault is None and isinstance(inner, dict):
        fault = inner.get("Fault")
    if fault is None:
        return None
    errors = (fault.get("Error") or fault.get("error")) if isinstance(fault, dict) else None
    return [str(e.get("code")) for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []


def _quoted(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _marker(invoice_id: uuid.UUID) -> str:
    """In the invoice's private note, which the customer does not see."""
    return f"AI Inbox invoice {invoice_id}"


def _object(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise AccountingProblem(SyncError.INVALID_ANSWER)
    return value


def _ref(data: Any, name: str) -> str | None:
    ref = data.get(name) if isinstance(data, dict) else None
    value = ref.get("value") if isinstance(ref, dict) else None
    return value if isinstance(value, str) and value else None


def _id(data: Any) -> str:
    value = data.get("Id") if isinstance(data, dict) else None
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        raise AccountingProblem(SyncError.INVALID_ANSWER)
    return value


def _receipt(data: Any) -> Receipt:
    external_id = _id(data)
    number, total = data.get("DocNumber"), data.get("TotalAmt")
    if isinstance(total, bool) or not isinstance(total, int | Decimal) or not 0 <= total < 10**13:
        raise AccountingProblem(SyncError.INVALID_ANSWER)
    return Receipt(
        external_id=external_id,
        number=number[:64] if isinstance(number, str) and number else None,
        total=Decimal(total).quantize(Decimal("0.01")),
    )
