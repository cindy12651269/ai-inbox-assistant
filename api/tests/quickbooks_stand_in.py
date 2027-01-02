"""QuickBooks Online's sandbox as Intuit documents it, in memory, as an httpx transport. Test only.

It keeps customers, items and invoices, answers a repeated `requestid` with the first answer, ignores
upper and lower case in queries, and gives a new refresh token on every refresh, after which the old
one is refused. Any other host is an error.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from decimal import Decimal
from urllib.parse import parse_qs

import httpx

API_HOST, TOKEN_HOST = "sandbox-quickbooks.api.intuit.com", "oauth.platform.intuit.com"
COMPANY = "9130350000000001"
CLIENT_ID, CLIENT_SECRET = "ABmadeUpClientId", "madeUpClientSecret"

Answer = httpx.Response | Exception
Override = Callable[["StandIn", httpx.Request], Answer | None]


def fault(code: str, status: int = 400) -> httpx.Response:
    error = {"Message": "words with a secret value", "Detail": "Maple & Co", "code": code}
    return httpx.Response(status, json={"Fault": {"Error": [error], "type": "ValidationFault"}})


class StandIn(httpx.BaseTransport):
    def __init__(self) -> None:
        self.country = "US"
        self.preferences = {
            "CurrencyPrefs": {"MultiCurrencyEnabled": False, "HomeCurrency": {"value": "USD"}},
            "SalesFormsPrefs": {"CustomTxnNumbers": True},
        }
        self.items = [{"Id": "1", "Name": "Services", "Type": "Service"}]
        self.customers: list[dict] = []
        self.taken: set[str] = set()  # names of vendors and employees, and of customers made inactive
        self.invoices: list[dict] = []
        self.remembered: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.refreshes = 0
        self.access, self.refresh = "access-0", "refresh-0"
        self.ended = False
        self.code = "made-up-code"
        # step -> what to do on its next calls, in turn; None: answer as usual
        self.next: dict[str, list[Override | Answer | None]] = {}

    def __call__(self) -> StandIn:
        return self

    def __exit__(self, *exc) -> None:
        pass

    def steps(self) -> list[str]:
        return [self.step(r) for r in self.requests]

    @staticmethod
    def step(request: httpx.Request) -> str:
        if request.url.host == TOKEN_HOST:
            return "token"
        name = request.url.path.split("/")[4]
        if name == "query":
            return "find " + re.search(r"FROM (\w+)", request.url.params["query"]).group(1)
        return f"create {name}" if request.method == "POST" else name

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.step(request)
        planned = self.next.get(step) or [None]
        answer = planned.pop(0)
        if callable(answer):
            answer = answer(self, request)
        if isinstance(answer, Exception):
            raise answer
        return answer or self.usual(step, request)

    def usual(self, step: str, request: httpx.Request) -> httpx.Response:
        if step == "token":
            return self._token(request)
        assert request.url.host == API_HOST and request.url.path.startswith(f"/v3/company/{COMPANY}/")
        assert request.url.params["minorversion"] == "75"
        if request.headers["authorization"] != f"Bearer {self.access}":
            return fault("3200", 401)
        if step == "companyinfo":
            return httpx.Response(200, json={"CompanyInfo": {"Country": self.country}})
        if step == "preferences":
            return httpx.Response(200, json={"Preferences": self.preferences})
        if step.startswith("find"):
            return self._query(step.split()[1], request.url.params["query"])
        return self._create(step.split()[1], request)

    def lost(self, error: Exception | None = None) -> Override:
        """The step is done, and its answer does not arrive."""

        def override(_, request):
            self.usual(self.step(request), request)
            return error or httpx.ReadTimeout("made-up words")

        return override

    def _token(self, request: httpx.Request) -> httpx.Response:
        pair = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if request.headers["authorization"] != f"Basic {pair}":
            return httpx.Response(401, json={"error": "invalid_client"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form["grant_type"] == "authorization_code":
            good = form["code"] == self.code and form["redirect_uri"] == "http://localhost:8765/callback"
            self.code = None
        else:
            good = form["refresh_token"] == self.refresh and not self.ended
        if not good:
            return httpx.Response(400, json={"error": "invalid_grant"})
        self.refreshes += 1
        self.access, self.refresh = f"access-{self.refreshes}", f"refresh-{self.refreshes}"
        return httpx.Response(
            200,
            json={
                **{"access_token": self.access, "refresh_token": self.refresh, "token_type": "bearer"},
                **{"expires_in": 3600, "x_refresh_token_expires_in": 8640000},
            },
        )

    def _query(self, entity: str, query: str) -> httpx.Response:
        def value(name: str) -> str | None:
            found = re.search(rf"{name} >?= '((?:\\.|[^'\\])*)'", query)
            return re.sub(r"\\(.)", r"\1", found.group(1)) if found else None

        if entity == "Invoice":
            rows = [x for x in self.invoices if x["CustomerRef"]["value"] == value("CustomerRef")]
            assert value("MetaData.CreateTime")
        else:
            rows, name = {
                "Customer": (self.customers, "DisplayName"),
                "Item": (self.items, "Name"),
            }[entity]
            rows = [x for x in rows if x[name].lower() == value(name).lower()]
        return httpx.Response(200, content=_json({"QueryResponse": {entity: rows} if rows else {}}))

    def _create(self, name: str, request: httpx.Request) -> httpx.Response:
        request_id = request.url.params["requestid"]
        assert len(request_id) <= 50
        if request_id not in self.remembered:
            body = json.loads(request.content, parse_float=Decimal)
            made = self._customer(body) if name == "customer" else self._invoice(body)
            if isinstance(made, httpx.Response):
                return made
            self.remembered[request_id] = made
        return httpx.Response(200, content=_json({name.capitalize(): self.remembered[request_id]}))

    def _customer(self, body: dict) -> dict | httpx.Response:
        names = {c["DisplayName"].lower() for c in self.customers} | {n.lower() for n in self.taken}
        if body["DisplayName"].lower() in names:
            return fault("6240")
        made = {"Id": str(50 + len(self.customers)), "CurrencyRef": {"value": "USD"}, **body}
        self.customers.append(made)
        return made

    def _invoice(self, body: dict) -> dict | httpx.Response:
        if body.get("DocNumber") in {x["DocNumber"] for x in self.invoices}:
            return fault("6140")
        made = {
            "Id": str(100 + len(self.invoices)),
            "DocNumber": str(1001 + len(self.invoices)),
            "TotalAmt": sum(line["Amount"] for line in body["Line"]),
            **body,
        }
        self.invoices.append(made)
        return made


def _json(value: dict) -> bytes:
    return json.dumps(value, default=float).encode()
