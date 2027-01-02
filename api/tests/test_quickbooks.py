"""QuickBooks Online and its connection (task 2.14, ADR 0048), against a stand-in in memory and a server
on this machine. Nothing outside this computer is called. Synthetic data only."""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from app.accounting import quickbooks_auth as auth
from app.accounting.http import exchange, limited
from app.accounting.quickbooks import SANDBOX_URL, QuickBooks, exact_json
from app.accounting.quickbooks_auth import Connection, TokenSource
from app.cli import quickbooks_auth as cli
from app.config import QuickBooksSettings
from app.domain.accounting import AccountingProblem, NewInvoice, SyncError
from app.domain.invoices import RETRY_AFTER
from tests.factories import NOW, ORG
from tests.quickbooks_stand_in import CLIENT_ID, CLIENT_SECRET, COMPANY, StandIn, fault
from tests.test_extraction_push import loopback  # noqa: F401
from tests.test_invoices import ENV, NAME, NUMBER, Box

INVOICE = NewInvoice(
    id=uuid.UUID("5e1f0a11-0000-4000-8000-00000000000a"),
    **{"round": 0, "customer_name": NAME, "number": NUMBER},
    **{"issue_date": date(2026, 11, 9), "due_date": date(2026, 12, 9)},
    **{"total": Decimal("1240.10"), "currency": "USD"},
)


def changed(**values) -> NewInvoice:
    return NewInvoice(**{**INVOICE.__dict__, **values})


class Kit:
    def __init__(self, path) -> None:
        self.there = StandIn()
        self.time = 1_000_000.0
        self.settings = QuickBooksSettings(CLIENT_ID, CLIENT_SECRET, COMPANY, ORG, path)
        self.store()
        self.quickbooks = self.client()

    def store(self, **values) -> None:
        self.settings.token_path.parent.mkdir(mode=0o700, exist_ok=True)
        stored = {
            **{"company_id": COMPANY, "access_token": "access-0", "refresh_token": "refresh-0"},
            **{"expires_at": self.time + 3600, "refresh_expires_at": self.time + 8640000, **values},
        }
        Connection(**stored).save(self.settings.token_path)

    def stored(self) -> Connection:
        return Connection.load(self.settings.token_path)

    def tokens(self, **kw) -> TokenSource:
        return TokenSource(self.settings, **{"transport": self.there, "clock": lambda: self.time, **kw})

    def client(self, **kw) -> QuickBooks:
        return QuickBooks(self.settings, self.tokens(), **{"transport": self.there, **kw})

    def sent(self, step: str) -> dict:
        [request] = [r for r in self.there.requests if self.there.step(r) == step]
        return json.loads(request.content, parse_float=Decimal)


@pytest.fixture
def kit(tmp_path):
    return Kit(tmp_path / ".secrets" / "quickbooks_token.json")


def refused(call) -> tuple[str, str]:
    with pytest.raises(AccountingProblem) as caught:
        call()
    assert str(caught.value) == caught.value.error
    return caught.value.error.value, caught.value.then.value


# --- customers ------------------------------------------------------------------------------------


def test_a_customer_is_made_with_a_name_only_and_then_found(kit):
    first = kit.quickbooks.customer(INVOICE)
    assert kit.sent("create customer") == {"DisplayName": NAME}
    assert kit.quickbooks.customer(changed(id=uuid.uuid4())) == first
    assert len(kit.there.customers) == 1


@pytest.mark.parametrize("name", ["Adam's Candy Shop", "Back\\slash", "O'Neil \\' OR Id > '0", 'Quote "x"'])
def test_a_name_cannot_change_the_query(kit, name):
    kit.there.customers = [{"Id": "7", "DisplayName": "Somebody else"}, {"Id": "8", "DisplayName": name}]
    assert kit.quickbooks.customer(changed(customer_name=name)) == "8"


def test_a_name_that_is_not_exactly_the_same_is_never_used(kit):
    kit.there.customers = [{"Id": "7", "DisplayName": NAME.upper()}]
    assert refused(lambda: kit.quickbooks.customer(INVOICE)) == ("customer_name_taken", "stop")
    assert "create customer" not in kit.there.steps()


def test_a_name_that_another_kind_of_record_has_is_for_a_person(kit):
    kit.there.taken = {NAME}
    with pytest.raises(AccountingProblem) as caught:
        kit.quickbooks.customer(INVOICE)
    assert (caught.value.error, caught.value.refused) == (SyncError.CUSTOMER_NAME_TAKEN, True)


def test_several_customers_with_the_name_are_for_a_person(kit):
    kit.there.customers = [{"Id": i, "DisplayName": NAME} for i in "78"]
    assert refused(lambda: kit.quickbooks.customer(INVOICE)) == ("several_customers", "stop")


def test_a_customer_that_another_worker_has_just_made_is_used(kit):
    def made_meanwhile(there, request):
        there.customers.append({"Id": "7", "DisplayName": NAME})

    kit.there.next["create customer"] = [made_meanwhile]
    assert kit.quickbooks.customer(INVOICE) == "7" and len(kit.there.customers) == 1


def test_an_existing_customer_is_never_changed(kit):
    before = {"Id": "7", "DisplayName": NAME, "Notes": "x"}
    kit.there.customers = [dict(before)]
    kit.quickbooks.create_invoice(INVOICE, kit.quickbooks.customer(INVOICE))
    assert kit.there.customers == [before]
    assert [s for s in kit.there.steps() if s.startswith("create")] == ["create invoice"]


# --- the invoice ----------------------------------------------------------------------------------


def test_the_invoice_is_one_untaxed_line_with_the_exact_total(kit):
    receipt = kit.quickbooks.create_invoice(INVOICE, "7")
    assert (receipt.external_id, receipt.number, receipt.total) == ("100", NUMBER, Decimal("1240.10"))
    line = {"ItemRef": {"value": "1"}, "TaxCodeRef": {"value": "NON"}}
    assert kit.sent("create invoice") == {
        "CustomerRef": {"value": "7"},
        "Line": [
            {
                "DetailType": "SalesItemLineDetail",
                "Amount": Decimal("1240.10"),
                "SalesItemLineDetail": line,
            }
        ],
        "PrivateNote": f"AI Inbox invoice {INVOICE.id}, document number {NUMBER}",
        **{"DocNumber": NUMBER, "TxnDate": "2026-11-09", "DueDate": "2026-12-09"},
        # So that QuickBooks emails it to nobody.
        **{"AllowOnlineCreditCardPayment": False, "AllowOnlineACHPayment": False, "EmailStatus": "NotSet"},
    }


@pytest.mark.parametrize("total", ["0.01", "0.10", "19.99", "1234567.89", "9999999999.99", "4.35"])
def test_amounts_leave_as_exactly_their_digits(total):
    body = exact_json({"Amount": Decimal(total), "Name": "x"})
    assert body == f'{{"Amount": {total}, "Name": "x"}}'.encode()


def test_a_company_that_numbers_its_invoices_itself_gets_no_number(kit):
    kit.there.preferences["SalesFormsPrefs"] = {"CustomTxnNumbers": False}
    receipt = kit.quickbooks.create_invoice(INVOICE, "7")
    assert "DocNumber" not in kit.sent("create invoice") and receipt.number == "1001"


def test_currencies(kit):
    euro = changed(currency="EUR")
    assert refused(lambda: kit.quickbooks.customer(euro)) == ("currency_not_enabled", "stop")
    assert "create customer" not in kit.there.steps()
    kit.there.preferences["CurrencyPrefs"]["MultiCurrencyEnabled"] = True
    other = kit.client()
    other.create_invoice(euro, other.customer(euro))
    assert kit.sent("create customer")["CurrencyRef"] == {"value": "EUR"}
    assert kit.sent("create invoice")["CurrencyRef"] == {"value": "EUR"}
    dollars = changed(id=uuid.uuid4())  # the same customer, who has another currency
    assert refused(lambda: other.customer(dollars)) == ("customer_currency", "stop")


def test_what_the_company_or_the_document_does_not_allow(kit):
    long = changed(number="X" * 22)
    assert refused(lambda: kit.quickbooks.create_invoice(long, "7")) == ("number_not_supported", "stop")
    greek = changed(customer_name="Ωmega")
    assert refused(lambda: kit.quickbooks.customer(greek)) == ("name_not_supported", "stop")
    kit.there.items = [{"Id": "2", "Name": "Services", "Type": "Category"}]
    assert refused(lambda: kit.quickbooks.create_invoice(INVOICE, "7")) == ("item_missing", "stop")
    kit.there.country = "DE"
    assert refused(lambda: kit.client().customer(INVOICE)) == ("company_not_supported", "stop")
    assert not [s for s in kit.there.steps() if s.startswith("create")]


# --- no doubles -----------------------------------------------------------------------------------


def test_a_repeated_create_is_the_same_request(kit):
    first = kit.quickbooks.create_invoice(INVOICE, "7")
    assert kit.quickbooks.create_invoice(INVOICE, "7") == first and len(kit.there.invoices) == 1
    ids = [r.url.params["requestid"] for r in kit.there.requests if r.method == "POST"]
    assert ids == [f"{INVOICE.id.hex}-i0"] * 2
    assert kit.quickbooks.find_invoice(INVOICE, "7", NOW) == first


def test_only_our_own_invoice_is_found(kit):
    assert kit.quickbooks.find_invoice(INVOICE, "7", NOW) is None
    kit.quickbooks.create_invoice(changed(id=uuid.uuid4()), "7")  # the same values, but another one
    assert kit.quickbooks.find_invoice(INVOICE, "7", NOW) is None
    query = kit.there.requests[-1].url.params["query"]
    assert "CustomerRef = '7'" in query and "MetaData.CreateTime >= '2026-12-08T" in query


def test_a_list_that_was_cut_is_no_proof(kit):
    kit.there.invoices = [
        {"Id": str(n), "CustomerRef": {"value": "7"}, "TotalAmt": 1, "DocNumber": str(n)} for n in range(1000)
    ]
    assert refused(lambda: kit.quickbooks.find_invoice(INVOICE, "7", NOW)) == ("lookup_unclear", "stop")


@pytest.fixture
def box(app_db, kit):
    made = Box(*app_db)
    made.program = kit.quickbooks
    return made


def test_the_whole_way_with_the_worker(box, kit):
    box.confirmed(values={"total": "1,240.10"})
    assert box.syncer().tick() == 0.0
    row = box.row()
    assert (row.state, row.external_number, row.external_total) == ("synced", NUMBER, Decimal("1240.10"))
    assert kit.there.steps() == [
        *("companyinfo", "preferences", "find Customer", "create customer"),
        *("find Item", "create invoice"),
    ]


@pytest.mark.parametrize(
    "error", [None, httpx.RemoteProtocolError("made-up words"), httpx.ReadError("made-up words")]
)
@pytest.mark.parametrize("step", ["create customer", "create invoice"])
def test_a_lost_answer_makes_no_second_record(box, kit, step, error):
    box.confirmed()
    kit.there.next[step] = [kit.there.lost(error)]
    syncer = box.syncer()
    syncer.tick()
    assert box.row().error_code == ("timeout" if error is None else "network_error")
    box.now += RETRY_AFTER[0]
    syncer.tick()
    assert box.row().state == "synced"
    assert (len(kit.there.customers), len(kit.there.invoices)) == (1, 1)
    assert kit.there.steps().count(step) == 1  # it was found, and not sent again


def test_a_create_that_was_not_found_is_repeated_as_the_same_request(box, kit):
    """The lookup does not see it yet: then the request id is what prevents a second one."""
    box.confirmed()
    kit.there.next = {
        "create invoice": [kit.there.lost()],
        "find Invoice": [httpx.Response(200, json={"QueryResponse": {}})],
    }
    box.syncer().tick()
    box.now += RETRY_AFTER[0]
    box.syncer().tick()
    assert box.row().state == "synced" and len(kit.there.invoices) == 1
    assert kit.there.steps().count("create invoice") == 2


def test_after_a_clear_no_the_next_try_is_a_new_request(box, kit):
    """Else QuickBooks could answer with the old refusal again."""
    box.confirmed()
    kit.there.next["create invoice"] = [fault("6000")]
    box.syncer().tick()
    assert (box.row().state, box.row().error_code, box.row().http_status) == ("failed", "refused", 400)
    box.again()
    box.syncer().tick()
    ids = [r.url.params["requestid"][-3:] for r in kit.there.requests if "/invoice" in r.url.path]
    assert box.row().state == "synced" and ids == ["-i0", "-i1"]


# --- answers --------------------------------------------------------------------------------------

ANSWERS = [
    (fault("6000"), "refused", "stop"),
    (fault("6140"), "number_taken", "stop"),
    (fault("6210"), "books_closed", "stop"),
    (fault("600"), "repeated_request", "retry"),
    (fault("6000", 200), "refused", "stop"),  # a 200 that holds an error
    (httpx.Response(400, text="<html>"), "refused", "stop"),
    (fault("3100", 403), "not_allowed", "pause"),
    (httpx.Response(429), "rate_limited", "retry"),
    (httpx.Response(500), "server_error", "retry"),
    (fault("10000", 503), "server_error", "retry"),
    (httpx.Response(302, headers={"location": "https://elsewhere.example/"}), "redirected", "retry"),
    (httpx.Response(200, text="not JSON"), "invalid_answer", "retry"),
    (httpx.Response(200, json={"Invoice": {"DocNumber": "1"}}), "invalid_answer", "retry"),
    (httpx.ConnectError("x"), "connect_failed", "retry"),
    (httpx.ConnectTimeout("x"), "timeout", "retry"),
    (RuntimeError("words with a secret value"), "unexpected", "retry"),
]


@pytest.mark.parametrize(("answer", "error", "then"), ANSWERS, ids=lambda v: str(v)[:40])
def test_each_answer_to_a_create_has_one_meaning(kit, answer, error, then):
    kit.there.next["create invoice"] = [answer]
    with pytest.raises(AccountingProblem) as caught:
        kit.quickbooks.create_invoice(INVOICE, "7")
    got = caught.value
    assert (got.error.value, got.then.value) == (error, then)
    assert got.refused is (then == "stop") and got.wait_s == (60 if error == "rate_limited" else 0)
    assert str(got) == error and got.__context__ is None or "secret" not in str(got)
    assert kit.there.steps().count("create invoice") == 1  # no redirect is followed


# --- the connection -------------------------------------------------------------------------------


def test_an_expired_token_is_refreshed_and_the_new_refresh_token_kept(kit):
    kit.time += 3590  # a little early
    kit.quickbooks.customer(INVOICE)
    assert (kit.stored().access_token, kit.stored().refresh_token) == ("access-1", "refresh-1")
    kit.time += 3600
    kit.client().ready()  # another process, which reads what the first one wrote
    assert kit.stored().refresh_token == "refresh-2" and not kit.there.ended


def test_a_token_that_ended_early_is_refreshed_once_and_the_call_repeated(kit):
    kit.there.access = "access-9"
    kit.quickbooks.customer(INVOICE)
    assert kit.there.steps()[:3] == ["companyinfo", "token", "companyinfo"]
    assert kit.there.refreshes == 1


def test_the_file_is_the_owners_and_is_replaced_whole(kit, monkeypatch):
    path = kit.settings.token_path
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.read_text()

    def crash(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", crash)
    kit.time += 3600
    assert refused(kit.quickbooks.ready) == ("unexpected", "retry")
    assert path.read_text() == before
    assert [p.name for p in path.parent.iterdir() if p.name.startswith(".token-")] == []


def test_two_processes_refresh_once_and_lose_no_token(kit):
    """Separate lock handles, as two processes have. The second one waits and reads the new token."""
    kit.time += 3600
    inside, both = [], threading.Barrier(2, timeout=20)

    def slow(there, request):
        inside.append(1)
        time.sleep(0.3)

    kit.there.next["token"] = [slow, slow]
    got = []

    def work():
        source = kit.tokens()
        both.wait()
        got.append(source.access_token())

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert got == ["access-1"] * 2 and len(inside) == kit.there.refreshes == 1
    assert kit.stored().refresh_token == "refresh-1"


def test_another_process_is_waited_for_but_not_for_ever(kit):
    kit.time += 3600
    lock = auth._Lock(kit.settings.token_path)
    assert lock.take(0)
    assert refused(kit.tokens(lock_wait_s=0.1).access_token) == ("timeout", "retry")
    lock.release()
    assert kit.tokens().access_token() == "access-1"


def test_a_refresh_that_answers_too_late_is_still_stored(kit):
    kit.time += 3600

    def late(there, request):
        time.sleep(0.5)

    kit.there.next["token"] = [late]
    assert refused(kit.tokens(timeout_s=0.1).access_token) == ("timeout", "retry")
    assert kit.tokens().access_token() == "access-1"  # it waited for the first one's lock
    assert kit.there.refreshes == 1


@pytest.mark.parametrize("how", ["ended", "no file", "broken file", "another company", "other keys"])
def test_a_connection_that_is_not_there_pauses_the_step(box, kit, how):
    box.confirmed()
    path, error = kit.settings.token_path, "not_connected"
    if how == "ended":
        kit.there.ended, kit.there.access, error = True, "access-9", "connection_ended"
        kit.time += 3600
    elif how == "no file":
        path.unlink()
    elif how == "broken file":
        path.write_text("{")
    elif how == "another company":
        kit.store(company_id="1")
    else:
        kit.time += 3600
        kit.there.next["token"], error = (
            [httpx.Response(401, json={"error": "invalid_client"})],
            "client_refused",
        )
    assert box.syncer().tick() == 60.0
    row = box.row()
    assert (row.state, row.attempts, row.error_code) == ("pending", 0, error)
    assert "create customer" not in kit.there.steps()


def test_a_connection_that_ends_during_a_job_is_asked_before_the_next_claim(box, kit):
    box.confirmed()
    kit.there.next["find Customer"] = [fault("3100", 403)]
    kit.there.next["companyinfo"] = [None, fault("3100", 403)]
    syncer = box.syncer()
    assert syncer.tick() == 60.0
    version = box.row().version
    box.clock += 60
    assert syncer.tick() == 120.0 and box.row().version == version  # not claimed
    assert box.row().attempts == 0 and len(box.audit("invoice.paused")) == 1
    box.clock += 120
    assert syncer.tick() == 0.0 and box.row().state == "synced"


def test_no_token_or_value_is_shown(box, kit, caplog):
    caplog.set_level(logging.DEBUG)
    box.confirmed()
    kit.there.next = {"create invoice": [RuntimeError("words with a secret value"), fault("6000")]}
    kit.time += 3600
    for _ in range(2):
        box.syncer().tick()
        box.now += RETRY_AFTER[0]
    told = "\n".join([caplog.text, *box.lines, *(str(a.payload) for a in box.audit())])
    told += repr(kit.quickbooks) + repr(kit.tokens()) + repr(kit.stored()) + repr(kit.settings)
    hidden = (NAME, NUMBER, "1240", "secret", "access-", "refresh-", CLIENT_ID, CLIENT_SECRET, COMPANY)
    assert [v for v in hidden if v in told.replace("client_secret", "")] == []
    with box.session(box.owner) as s:
        from app.db.models import Invoice

        assert "access-" not in str([vars(x) for x in s.query(Invoice)])


# --- over real HTTP, on this machine --------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_not_followed(loopback, status):  # noqa: F811
    server, url = loopback
    server.status, server.location = status, url
    assert exchange("POST", url, headers={}, content=b"{}").status == status
    assert len(server.requests) == 1


def test_the_time_limit_is_for_the_whole_call(loopback):  # noqa: F811
    server, url = loopback
    server.drip = True
    started = time.monotonic()
    with pytest.raises(AccountingProblem, match="timeout"):
        limited(lambda: exchange("POST", url, headers={}, content=b"{}", timeout_s=0.5), 0.5, "t")
    assert time.monotonic() - started < 3


def test_every_request_goes_to_the_sandbox(box, kit):
    box.confirmed()
    kit.time += 3600
    box.syncer().tick()
    assert {r.url.host for r in kit.there.requests} == {
        urlsplit(SANDBOX_URL).hostname,
        "oauth.platform.intuit.com",
    }
    assert all(r.url.scheme == "https" for r in kit.there.requests)


# --- the command ----------------------------------------------------------------------------------


def _browser(answers, port, said):
    """What a browser does: one visit after the other, each with the state from the address."""
    while not any(s.startswith("http") for s in said):
        time.sleep(0.01)
    [address] = [s for s in said if s.startswith("http")]
    state = parse_qs(urlsplit(address).query)["state"][0]
    for answer in answers:
        query = urlencode({k: state if v == "STATE" else v for k, v in answer.items()})
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?{query}", timeout=5) as page:
                said.append(page.read().decode())
        except urllib.error.HTTPError as exc:
            said.append(f"refused {exc.code}")


def _connect(kit, monkeypatch, *answers, **kw):
    import socket

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setattr(cli, "REDIRECT_PORT", port)
    said: list[str] = []
    visitor = threading.Thread(target=_browser, args=(answers, port, said), daemon=True)
    visitor.start()
    try:
        cli.connect(kit.settings, kit.tokens(), say=said.append, **kw)
    finally:
        visitor.join(timeout=10)
    return said


GOOD = {"code": "made-up-code", "state": "STATE", "realmId": COMPANY}


def test_the_command_connects_once_the_state_is_right(kit, monkeypatch, loopback, capfd):  # noqa: F811
    kit.settings.token_path.unlink()
    said = _connect(kit, monkeypatch, {**GOOD, "state": "guessed"}, {"code": "x"}, GOOD)
    assert said[-3:] == ["refused 400", "refused 400", cli.DONE]
    assert kit.stored().refresh_token == "refresh-1" and kit.stored().company_id == COMPANY
    assert stat.S_IMODE(kit.settings.token_path.stat().st_mode) == 0o600
    address = urlsplit(said[1])
    query = {k: v[0] for k, v in parse_qs(address.query).items()}
    assert query.pop("state") and query == {
        "client_id": CLIENT_ID,
        "scope": "com.intuit.quickbooks.accounting",
        "redirect_uri": "http://localhost:8765/callback",
        "response_type": "code",
    }
    shown = "".join(capfd.readouterr()) + "".join(said)
    assert not any(v in shown for v in ("made-up-code", "access-1", "refresh-1", CLIENT_SECRET))


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ({"error": "access_denied", "state": "STATE"}, "not allowed"),
        ({**GOOD, "realmId": "1"}, "another company"),
    ],
)
def test_the_command_stores_nothing_else(kit, monkeypatch, loopback, answer, why):  # noqa: F811
    before = kit.stored()
    with pytest.raises(cli.AuthError, match=why):
        _connect(kit, monkeypatch, answer)
    assert kit.stored() == before and kit.there.requests == []


def test_the_command_does_not_wait_for_ever(kit, monkeypatch):
    with pytest.raises(cli.AuthError, match="no answer"):
        _connect(kit, monkeypatch, wait_s=0)


@pytest.mark.parametrize(
    ("env", "said"),
    [({}, "QUICKBOOKS_"), ({**ENV, "DEMO_MODE": "true", "DEMO_SECRET": "x" * 32}, "DEMO_MODE")],
)
def test_the_command_needs_its_settings(monkeypatch, env, said):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=said):
        cli.main([])


def test_check_says_whether_it_works_and_shows_no_token(kit):
    assert cli.check(kit.settings, kit.tokens()) == "connected; without any use it ends on 1970-04-22"
    kit.time, kit.there.ended = kit.time + 3600, True
    with pytest.raises(AccountingProblem, match="connection_ended"):
        cli.check(kit.settings, kit.tokens())
