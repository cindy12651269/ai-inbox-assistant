"""Send isolation: only the send layer may reach a MailProvider's `send()` (ADR 0001, 0007, 0035).

`outbound_problems` reads one file's syntax tree and lists every way in which it could put a message
on the network past the send layer. The real files must have none; each known bypass is a snippet
that must have one. This stops mistakes and shortcuts, not someone who hides the call on purpose
(a string built at run time and passed to an allowed `getattr`, say): that is for review.
"""

import ast
import re
import sys
from pathlib import Path

import pytest

API = Path(__file__).resolve().parent.parent
APP = API / "app"
SCRIPTS = API.parent / "scripts"

# Who may hold the adapters. Everyone else gets a provider from `app.send.providers`, or none.
MAIL_IMPORTERS = {
    "send/providers.py",
    "cli/backfill_rfc_ids.py",
    "cli/gmail_auth.py",
    "cli/measure_demo.py",
    "cli/outlook_auth.py",
    "cli/outlook_check.py",
    "cli/real_send_setup.py",
    "cli/seed_demo.py",
}
# Every library that can open a connection or run a program, and the only files that may import it.
NETWORK = {
    "smtplib": {"mail/imap_smtp.py"},
    "imaplib": {"mail/imap_smtp.py"},
    "googleapiclient": {"mail/gmail.py"},
    "google": {"mail/gmail.py"},
    "google_auth_httplib2": {"mail/gmail.py"},
    "google_auth_oauthlib": {"mail/gmail.py"},
    "httplib2": {"mail/gmail.py"},
    "httpx": {
        "accounting/http.py",  # to the org's own accounting program, never to a contact (ADR 0048)
        "crm/hubspot.py",  # to the customer's own CRM, never to a contact (ADR 0046)
        "llm/embeddings.py",
        "llm/ollama_provider.py",
        "llm/transient.py",
        "notices/client.py",  # to our own members, never to a contact (ADR 0047)
        "mail/outlook.py",
        "mail/outlook_auth.py",
        "notify/slack.py",  # to our own team, never to a contact
        "ocr/errors.py",
        "ocr/vision.py",
        "push/client.py",  # to the customer's own system, never to a contact (ADR 0042)
    },
    "anthropic": {"llm/anthropic_provider.py"},
    "openai": {"llm/openai_provider.py", "llm/transient.py", "ocr/errors.py", "ocr/vision.py"},
    "stripe": {"payments/stripe_gateway.py"},
    "urllib.request": {
        "auth/tokens.py",
        "scripts/check_sign_in.py",
        "scripts/security_scan.py",
        "scripts/smoke_demo.py",
    },
    "socket": {"scripts/check_sign_in.py"},
    "subprocess": {"cli/eval.py", "cli/local_web.py", "ocr/images.py", "scripts/check_sign_in.py"},
    "http.client": set(),
    "http.server": {"cli/quickbooks_auth.py"},  # one sign-in's answer, on this computer (ADR 0048)
    "ftplib": set(),
    "asyncio": set(),
    "multiprocessing": set(),
    "importlib": set(),  # importlib.resources is fine, see _forbidden_import
    "runpy": set(),
    "ctypes": set(),
}
# Third-party packages that cannot send. Any other one (twilio, resend, boto3...) is a problem until
# it is added here or above, so a new SDK is always a decision.
HARMLESS = {
    *("PIL", "alembic", "app", "fastapi", "jwt", "langgraph", "pdf2image", "pgvector", "psycopg"),
    *("pydantic", "pytesseract", "reportlab", "sqlalchemy", "starlette"),
}
SENDING_NAMES = {"send", "sendmail", "send_message", "sendall", "sendto"}
# The steps of a send inside the adapters.
ADAPTER_STEPS = SENDING_NAMES | {"_call", "_envelope", "_data", "_open_smtp", "docmd", "rcpt"}
ADAPTER_SENDERS = {"send", "_envelope", "_data", "_discard"}  # the functions they may be used in
# The login that a send worker tries at its start (#186): it may connect, and nothing more.
LOGIN_ONLY = ("mail/imap_smtp.py", "check_send_login", "_open_smtp")
DYNAMIC_GETATTR = {"services/ingest.py"}
PLAIN_DUNDERS = {"__cause__", "__init__", "__name__", "__table__", "__tablename__"}
PRIVATE_OK = {("api/demo.py", "_detail"), ("send/service.py", "_value2member_map_")}


def _modules():
    for path in APP.rglob("*.py"):
        yield path.relative_to(APP).as_posix(), ast.parse(path.read_text(), filename=str(path))


def _scripts():
    for path in SCRIPTS.glob("*.py"):
        yield f"scripts/{path.name}", ast.parse(path.read_text(), filename=str(path))


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def _imported_names(tree: ast.AST):
    """Dotted names, with what is taken from a module: `from urllib import request` too."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((a.name, node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield from ((f"{node.module}.{a.name}", node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield "a relative import", node.lineno  # would hide where a name comes from


def _within(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def _forbidden_import(rel: str, name: str) -> bool:
    if _within(name, "app.mail"):
        return rel not in MAIL_IMPORTERS and not rel.startswith("mail/")
    if _within(name, "importlib.resources"):
        return False
    for module, files in NETWORK.items():
        if _within(name, module):
            return rel not in files
    top = name.split(".")[0]
    return top not in sys.stdlib_module_names and top not in HARMLESS


def _nodes(tree: ast.AST, function: str | None = None):
    """Every node, with the name of the innermost function it is in."""
    for child in ast.iter_child_nodes(tree):
        inner = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else function
        yield child, inner
        yield from _nodes(child, inner)


def _is_self(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id in ("self", "cls")


def outbound_problems(rel: str, tree: ast.AST) -> list[str]:
    found = [f"{rel}:{line}: imports {n}" for n, line in _imported_names(tree) if _forbidden_import(rel, n)]

    def problem(node: ast.AST, what: str) -> None:
        found.append(f"{rel}:{node.lineno}: {what}")

    in_mail = rel.startswith("mail/")
    for node, function in _nodes(tree):
        if isinstance(node, ast.Attribute):
            # Any mention counts, not only a call: `f = provider.send` is how an alias starts.
            if in_mail and node.attr in ADAPTER_STEPS:
                setting = isinstance(node.ctx, ast.Store) and function == "__init__"
                login = (rel, function, node.attr) == LOGIN_ONLY
                if function not in ADAPTER_SENDERS and not setting and not login:
                    problem(node, f".{node.attr} outside send()")
            elif not in_mail and node.attr in SENDING_NAMES:
                problem(node, f".{node.attr}")
            elif (
                node.attr.startswith("_")
                and not _is_self(node.value)
                and (rel, node.attr) not in PRIVATE_OK
                and node.attr not in PLAIN_DUNDERS
            ):
                problem(node, f"private .{node.attr}")
        elif isinstance(node, ast.Constant) and node.value in SENDING_NAMES:
            problem(node, f"the name {node.value!r} as a string")  # getattr, methodcaller, attrgetter
        elif isinstance(node, ast.Name) and node.id in ("eval", "exec", "__import__", "vars", "globals"):
            problem(node, node.id)
        elif isinstance(node, ast.Name) and node.id == "getattr" and rel not in DYNAMIC_GETATTR:
            if not any(c.func is node and _constant_name(c) for c in ast.walk(tree) if _is_call(c)):
                problem(node, "getattr without a constant name")
    return found


def _is_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call)


def _constant_name(call: ast.Call) -> bool:
    return len(call.args) > 1 and isinstance(call.args[1], ast.Constant)


def test_nothing_goes_out_past_the_send_layer():
    problems = [p for rel, tree in (*_modules(), *_scripts()) for p in outbound_problems(rel, tree)]
    [only] = problems  # one mention of provider.send in the whole program
    assert only.startswith("send/service.py:") and only.endswith(": .send")


def test_the_allow_lists_name_only_files_that_need_them():
    """An entry whose file is gone or no longer imports the library is a hole nobody looks at."""
    names = {rel: {n for n, _ in _imported_names(tree)} for rel, tree in (*_modules(), *_scripts())}
    unused = [
        (module, rel)
        for module, files in {**NETWORK, "app.mail": MAIL_IMPORTERS}.items()
        for rel in files
        if not any(_within(n, module) for n in names.get(rel, ()))
    ]
    assert unused == []


BYPASSES = {
    "a direct call": ("services/x.py", "def f(p, m):\n    p.send(m)"),
    "an alias": ("services/x.py", "def f(p, m):\n    go = p.send\n    go(m)"),
    "a partial": ("cli/x.py", "from functools import partial\ndef f(p, m):\n    partial(p.send, m)()"),
    "a lambda passed on": ("api/x.py", "def f(run, p, m):\n    run(lambda: p.send(m))"),
    "getattr": ("cli/x.py", "def f(p, m):\n    getattr(p, 'send')(m)"),
    "getattr with a built name": ("cli/x.py", "def f(p, m, n):\n    getattr(p, n)(m)"),
    "getattr under another name": ("cli/x.py", "def f(p, m, n):\n    g = getattr\n    g(p, n)(m)"),
    "methodcaller": (
        "services/x.py",
        "from operator import methodcaller\ndef f(p, m):\n    methodcaller('send', m)(p)",
    ),
    "the class's method": ("services/x.py", "def f(p, m):\n    type(p).__dict__['send'](p, m)"),
    "__getattribute__": ("services/x.py", "def f(p, n, m):\n    p.__getattribute__(n)(m)"),
    "vars": ("services/x.py", "def f(p, n, m):\n    vars(type(p))[n](p, m)"),
    "a second call in the send layer": ("send/x.py", "def f(p, m):\n    p.send(m)"),
    "a message in the login check": (
        "mail/imap_smtp.py",
        "def check_send_login(self, a, b):\n    self._open_smtp(a, b).sendmail(a, b, 'x')",
    ),
    "a recipient in the login check": (
        "mail/imap_smtp.py",
        "def check_send_login(self, smtp):\n    smtp.rcpt('a@example.com')",
    ),
    "a connection in another function": (
        "mail/imap_smtp.py",
        "def check(self, a, b):\n    return self._open_smtp(a, b)",
    ),
    "the login check's connection in another adapter": (
        "mail/gmail.py",
        "def check_send_login(self, a, b):\n    return self._open_smtp(a, b)",
    ),
    "the provider's Gmail client": ("cli/real_send_setup.py", "def f(gmail):\n    gmail._service.users()"),
    "the provider's Graph call": ("cli/outlook_check.py", "def f(p):\n    p._call('POST', '/sendMail', {})"),
    "SMTP in a command": ("cli/x.py", "import smtplib"),
    "SMTP through the adapter": ("services/x.py", "from app.mail.imap_smtp import open_smtp"),
    "an adapter in the API": ("api/x.py", "from app.mail.gmail import GmailProvider"),
    "an adapter module": ("services/x.py", "from app import mail"),
    "HTTP in a service": ("services/x.py", "import httpx"),
    "HTTP in the notifier's package": ("notify/x.py", "from httpx import post"),
    "HTTP next to the webhook client": ("push/x.py", "import httpx"),
    "HTTP next to the HubSpot module": ("crm/syncer.py", "import httpx"),
    "a reply from the CRM path": ("services/crm_sync.py", "def f(p, m):\n    p.send(m)"),
    "HTTP next to the notice client": ("notices/x.py", "import httpx"),
    "HTTP next to the accounting client": ("accounting/quickbooks.py", "import httpx"),
    "a server in the accounting step": ("accounting/x.py", "from http.server import HTTPServer"),
    "Resend's own package": ("notices/client.py", "import resend"),
    "urllib": ("cli/x.py", "from urllib import request"),
    "http.client": ("services/x.py", "from http.client import HTTPSConnection"),
    "a socket": ("services/x.py", "import socket"),
    "a program": ("services/x.py", "import subprocess"),
    "a new SDK": ("services/x.py", "import twilio.rest"),
    "another SDK": ("notify/x.py", "from sendgrid import SendGridAPIClient"),
    "importlib": ("services/x.py", "import importlib"),
    "__import__": ("services/x.py", "def f():\n    return __import__('smtp' + 'lib')"),
    "a relative import": ("services/x.py", "from . import y"),
    "a second sender in the Gmail adapter": (
        "mail/gmail.py",
        "class G:\n    def forward(self, b):\n        self._service.users().messages().send(body=b)",
    ),
    "a second sender in the Outlook adapter": (
        "mail/outlook.py",
        "class O:\n    def forward(self, i):\n        self._call('POST', f'/{i}/forward', {})",
    ),
    "a second sender in the SMTP adapter": (
        "mail/imap_smtp.py",
        "class I:\n    def forward(self, s, raw):\n        self._data(s, raw)",
    ),
    "a script": ("scripts/x.py", "import httpx"),
}


@pytest.mark.parametrize("name", BYPASSES)
def test_each_bypass_is_caught(name):
    rel, source = BYPASSES[name]
    assert outbound_problems(rel, ast.parse(source)) != []


def test_ordinary_code_is_not_a_problem():
    source = "import json\nfrom app.send import service\ndef f(x):\n    return getattr(x, 'status', None)"
    assert outbound_problems("services/x.py", ast.parse(source)) == []


def _names_used(tree: ast.AST) -> set[str]:
    imported = {name.rsplit(".", 1)[-1] for name, _ in _imported_names(tree)}
    return imported | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}


def test_the_extraction_webhook_reaches_no_message_draft_or_contact():
    """It may post to one address, so what it can read is kept to extractions (ADR 0042)."""
    trees = dict(_modules())
    users = {rel for rel, t in trees.items() if any(_within(n, "app.push") for n, _ in _imported_names(t))}
    assert users == {"cli/worker.py"}
    barred = {"Message", "MessageAttachment", "DraftRecord", "Contact", "ContactMemory", "Document"}
    for rel in (
        "push/client.py",
        "push/pusher.py",
        "services/extraction_push.py",
        "domain/extraction_push.py",
    ):
        assert _names_used(trees[rel]) & barred == set()


CRM_FILES = (
    *("crm/__init__.py", "crm/factory.py", "crm/fake.py", "crm/hubspot.py", "crm/syncer.py"),
    *("domain/crm.py", "services/crm_queue.py", "services/crm_sync.py"),
)
# All that the CRM path may take from the parts of the program that send and approve.
CRM_MAY_IMPORT = {
    *("app.send.deadline.DeadlineExceeded", "app.send.deadline.call_with_deadline"),
    *("app.services.review.Conflict", "app.services.review.NotFound", "app.services.review.utc"),
    "app.domain.drafts.DraftStatus",
}


def crm_problems(rel: str, tree: ast.AST) -> list[str]:
    """Every way in which a file of the CRM path could send mail, or approve or change a draft."""
    guarded = ("app.send", "app.mail", "app.services", "app.domain.drafts", "app.api", "app.cli")
    found = [
        f"{rel}: imports {name}"
        for name, _ in _imported_names(tree)
        if any(_within(name, g) for g in guarded)
        and not _within(name, "app.services.crm_sync")
        and name not in CRM_MAY_IMPORT
    ]
    for node in ast.walk(tree):
        called = node.func.id if _is_call(node) and isinstance(node.func, ast.Name) else None
        if called in ("update", "delete", "insert"):
            if [a.id for a in node.args if isinstance(a, ast.Name)] != ["CrmSync"]:
                found.append(f"{rel}:{node.lineno}: writes to another table")
        elif called in ("DraftRecord", "Message", "Contact", "Task"):
            found.append(f"{rel}:{node.lineno}: makes a {called}")
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and not _is_self(node.value):
            if not (rel == "services/crm_sync.py" and node.attr in ("steps", "version")):  # of the claim
                found.append(f"{rel}:{node.lineno}: sets .{node.attr}")
        elif (
            isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("draft.")
        ):
            found.append(f"{rel}:{node.lineno}: a draft's audit row")
    return found


def test_the_crm_path_cannot_send_or_approve():
    trees = dict(_modules())
    assert {r for r in trees if r.startswith("crm/") or "crm" in r.rsplit("/", 1)[-1]} == set(CRM_FILES)
    assert [p for rel in CRM_FILES for p in crm_problems(rel, trees[rel])] == []
    users = {rel for rel, t in trees.items() if any(_within(n, "app.crm") for n, _ in _imported_names(t))}
    assert {u for u in users if not u.startswith("crm/")} == {"cli/worker.py"}


@pytest.mark.parametrize(
    "source",
    [
        "from app.services.review import approve",
        "from app.services import review",
        "from app.send.service import send_draft",
        "from app.send import providers",
        "from app.mail.gmail import GmailProvider",
        "from app.domain.drafts import transition",
        "def f(s):\n    s.execute(update(DraftRecord).values(status='approved'))",
        "def f(draft):\n    draft.status = 'approved'",
        "def f(s):\n    s.add(Contact(email='a@example.com'))",
    ],
)
def test_each_way_to_send_or_approve_from_the_crm_path_is_caught(source):
    assert crm_problems("services/crm_sync.py", ast.parse(source)) != []


def test_only_the_hubspot_module_knows_hubspots_names():
    """Its name may be said where the provider is chosen; its fields, addresses and ids nowhere else."""
    names = ("hubapi", "hs_", "firstname", "associationTypeId", "HUBSPOT_DEFINED")
    knows = {
        p.relative_to(APP).as_posix() for p in APP.rglob("*.py") if any(n in p.read_text() for n in names)
    }
    assert knows == {"crm/hubspot.py"}


# All of the path that emails our own members (ADR 0047).
NOTICE_PATH = {
    "api/notices.py",
    "domain/notices.py",
    "notices/client.py",
    "notices/sender.py",
    "services/digest.py",
    "services/notices.py",
}
# Who else may use a part of it, and which part.
NOTICE_USERS = {
    "cli/worker.py": {"app.notices.client.ResendClient", "app.notices.sender.NoticeSender"},
    "config.py": {"app.domain.notices.is_sender"},
    "db/models.py": {f"app.domain.notices.{n}" for n in ("MAX_ADDRESS", "NoticeState", "NoticeType")},
    "domain/audit_view.py": {"app.domain.notices.CancelReason", "app.domain.notices.NoticeError"},
    "main.py": {"app.api.notices.router"},
    "services/billing.py": {
        "app.domain.notices.NoticeType",
        "app.services.notices.queue_invoice_notices",
    },
}


def _notice_imports(tree: ast.AST) -> set[str]:
    parts = (
        "app.notices",
        "app.api.notices",
        "app.domain.notices",
        "app.services.notices",
        "app.services.digest",
    )
    return {n for n, _ in _imported_names(tree) if any(_within(n, p) for p in parts)}


def test_the_notices_cannot_reach_a_contact_or_send_a_draft():
    """What the path can read is its own two tables and the membership; one file counts other rows."""
    trees = dict(_modules())
    barred = {"Message", "MessageAttachment", "DraftRecord", "Contact", "ContactMemory", "Document"}
    for rel in NOTICE_PATH - {"services/digest.py"}:
        assert _names_used(trees[rel]) & (barred | {"Extraction", "Task", "Org"}) == set(), rel
    for rel in NOTICE_PATH:
        imported = {n for n, _ in _imported_names(trees[rel])}
        # Nothing of the send layer but the time limit, and no mail adapter.
        sending = {n for n in imported if _within(n, "app.send") or _within(n, "app.mail")}
        assert sending <= {"app.send.deadline.DeadlineExceeded", "app.send.deadline.call_with_deadline"}, rel
        assert not any(_within(n, "app.domain.sending") or _within(n, "app.domain.mail") for n in imported)


def test_the_digest_reads_counts_only():
    tree = dict(_modules())["services/digest.py"]
    assert _names_used(tree) & {"Message", "Contact", "ContactMemory", "Document"} == set()
    models = {"DraftRecord", "Extraction", "Task", "model"}
    columns = {
        n.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in models
    }
    assert columns == {"org_id", "status"}
    selected = [c for c in ast.walk(tree) if _is_call(c) and getattr(c.func, "id", None) == "select"]
    assert [ast.unparse(c) for c in selected] == ["select(func.count())"]


def test_the_notices_address_comes_from_the_members_own_setting():
    """One call hands an address to Resend, and one function writes the address it comes from."""
    trees = dict(_modules())
    calls = [
        (rel, ast.unparse(n))
        for rel in NOTICE_PATH
        for n in ast.walk(trees[rel])
        if _is_call(n) and isinstance(n.func, ast.Attribute) and n.func.attr == "deliver"
    ]
    assert calls == [("notices/sender.py", "self._client.deliver(claim.notice_id, *ready)")]
    writes = [
        (rel, function)
        for rel, tree in trees.items()
        for n, function in _nodes(tree)
        if isinstance(n, ast.Attribute) and n.attr == "email" and isinstance(n.ctx, ast.Store)
        if rel in NOTICE_PATH
    ]
    assert writes == [("services/notices.py", "set_notice")]


def test_nothing_else_uses_the_notices_and_the_reply_path_least_of_all():
    used = {rel: names for rel, t in _modules() if rel not in NOTICE_PATH and (names := _notice_imports(t))}
    assert used == NOTICE_USERS
    reply = ("send/", "mail/", "flow/", "api/drafts.py", "services/review.py")
    assert not any(rel.startswith(reply) for rel in used)


# All of the path that creates invoices in an accounting program (ADR 0048).
INVOICE_PATH = {
    "accounting/__init__.py",
    "accounting/fake.py",
    "accounting/http.py",
    "accounting/quickbooks.py",
    "accounting/quickbooks_auth.py",
    "accounting/syncer.py",
    "cli/quickbooks_auth.py",
    "domain/accounting.py",
    "domain/invoices.py",
    "services/invoices.py",
}


def test_the_invoices_cannot_send_mail_or_read_messages():
    trees = dict(_modules())
    assert {rel for rel in trees if rel.startswith("accounting/")} <= INVOICE_PATH
    barred = {"Message", "MessageAttachment", "DraftRecord", "Contact", "ContactMemory", "Document"}
    allowed = {
        "app.config",
        "app.db",
        "app.domain",
        "app.accounting",
        "app.services.invoices",
        "app.services.review",  # its exceptions and `utc`, see below
        "app.send.deadline",
    }
    for rel in INVOICE_PATH:
        names = {n for n, _ in _imported_names(trees[rel]) if _within(n, "app")}
        names -= {"app.services.invoices"}
        assert _names_used(trees[rel]) & (barred | {"Task", "Org", "Member"}) == set(), rel
        assert all(any(_within(n, a) for a in allowed) for n in names), rel
        assert not any(_within(n, "app.domain.sending") or _within(n, "app.domain.mail") for n in names), rel
        review = {n.rsplit(".", 1)[-1] for n in names if _within(n, "app.services.review")}
        assert review <= {"Conflict", "InvalidInput", "NotFound", "utc"}, rel
    texts = {rel: (APP / rel).read_text() for rel in INVOICE_PATH}
    assert not [rel for rel, text in texts.items() if "/send" in text]  # QuickBooks can email one


def test_only_the_worker_and_the_command_reach_the_accounting_program():
    trees = dict(_modules())
    users = {
        rel: {n for n, _ in _imported_names(tree) if _within(n, "app.accounting")}
        for rel, tree in trees.items()
        if rel not in INVOICE_PATH
    }
    assert {rel: names for rel, names in users.items() if names} == {
        "cli/worker.py": {
            "app.accounting.quickbooks.QuickBooks",
            "app.accounting.quickbooks_auth.TokenSource",
            "app.accounting.syncer.InvoiceSyncer",
        }
    }
    # No route can connect, or read the token: the file's path is used in one module.
    paths = {
        rel
        for rel, tree in trees.items()
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute) and n.attr == "token_path"
    }
    assert paths == {"accounting/quickbooks_auth.py", "cli/quickbooks_auth.py"}


def test_only_the_quickbooks_modules_know_its_names():
    names = ("DisplayName", "DocNumber", "TotalAmt", "intuit.com", "requestid", "realmId", "CustomerRef")
    users = {rel for rel, _ in _modules() if any(n in (APP / rel).read_text() for n in names)}
    assert users == {"accounting/quickbooks.py", "accounting/quickbooks_auth.py", "cli/quickbooks_auth.py"}


def test_the_production_address_of_quickbooks_is_nowhere():
    """A sandbox company only. Production has the same name without `sandbox-`."""
    found = []
    for folder in (APP, SCRIPTS, API.parent / "web" / "lib", API.parent / "web" / "app"):
        for path in folder.rglob("*"):
            if path.suffix in (".py", ".ts", ".tsx", ".sh", ".json"):
                for host in re.findall(r"[\w.-]*quickbooks\.api\.intuit\.com", path.read_text()):
                    found.append((path.relative_to(API.parent).as_posix(), host))
    assert found == [("api/app/accounting/quickbooks.py", "sandbox-quickbooks.api.intuit.com")]
    # Nor is it put together from parts.
    text = (APP / "accounting/quickbooks.py").read_text()
    assert text.count("https://") == 1 and text.count("SANDBOX_URL") == 2


VOICE_FILES = (
    *("voice/__init__.py", "voice/vapi.py", "domain/voice.py", "services/voice.py", "api/voice.py"),
)
# All that the voice path may take from the rest of the program's services (ADR 0049).
VOICE_MAY_IMPORT = {
    *("app.send.deadline.DeadlineExceeded", "app.send.deadline.call_with_deadline"),
    *("app.services.kb.audit_query", "app.services.tasks.create_task", "app.services.notify.notify_task"),
    *("app.services.voice", "app.api.body.read_capped"),
    *(f"app.api.deps.{n}Dep" for n in ("Clock", "KnowledgeBase", "Notifier", "Session", "Settings")),
}
VOICE_MODELS = {"AuditLog", "Org", "Task"}


def voice_problems(rel: str, tree: ast.AST) -> list[str]:
    """Every way in which the voice path could reach more than a search and a new task."""
    guarded = ("app.send", "app.mail", "app.services", "app.domain.drafts", "app.api", "app.cli", "app.crm")
    guarded += ("app.accounting", "app.push", "app.notices")
    found = []
    for name, _ in _imported_names(tree):
        if any(_within(name, g) for g in guarded) and name not in VOICE_MAY_IMPORT:
            found.append(f"{rel}: imports {name}")
        if _within(name, "app.db.models") and name.rsplit(".", 1)[-1] not in VOICE_MODELS:
            found.append(f"{rel}: reads {name}")
    for node in ast.walk(tree):
        if (
            _is_call(node)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("update", "delete", "insert")
        ):
            found.append(f"{rel}:{node.lineno}: changes or deletes rows")
        elif _is_call(node) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("add", "add_all", "delete", "send", "approve"):
                found.append(f"{rel}:{node.lineno}: calls .{node.func.attr}")
    return found


def test_the_voice_path_only_searches_and_adds_tasks():
    trees = dict(_modules())
    assert {r for r in trees if "voice" in r.removesuffix(".py").split("/")} == set(VOICE_FILES)
    assert [p for rel in VOICE_FILES for p in voice_problems(rel, trees[rel])] == []


@pytest.mark.parametrize(
    "source",
    [
        "from app.services.review import approve",
        "from app.services.tasks import list_tasks",
        "from app.services import memory",
        "from app.send.service import send_draft",
        "from app.db.models import Message",
        "from app.db import models",
        "def f(s):\n    s.execute(delete(Task))",
        "def f(s, row):\n    s.delete(row)",
    ],
)
def test_each_way_out_of_the_voice_path_is_caught(source):
    assert voice_problems("services/voice.py", ast.parse(source)) != []


def test_only_the_vapi_module_knows_vapis_names():
    """The platform's name may be said where it is chosen; its fields, headers and words nowhere else."""
    names = ("toolCall", "tool-calls", "end-of-call", "endedReason", "x-signature", "customer-ended")
    knows = {
        p.relative_to(APP).as_posix() for p in APP.rglob("*.py") if any(n in p.read_text() for n in names)
    }
    assert knows == {"voice/vapi.py"}
    shared = {rel: t for rel, t in _modules() if rel in ("domain/voice.py", "services/voice.py")}
    assert not [n for t in shared.values() for n, _ in _imported_names(t) if _within(n, "app.voice")]


OCR_LIBRARIES = ("pytesseract", "pdf2image", "PIL", "reportlab")


def test_only_the_ocr_backends_and_the_generator_import_ocr_libraries():
    offenders = [
        f"{rel}: {m}"
        for rel, tree in _modules()
        if not rel.startswith("ocr/") and rel != "cli/make_documents.py"
        for m in _imports(tree)
        if m.split(".")[0] in OCR_LIBRARIES
    ]
    assert offenders == []


NETWORK_SDKS = ("openai", "anthropic", "httpx", "requests", "googleapiclient")
# The flow reaches models only through `app.llm.base.LLMProvider`; provider SDKs live in `app/llm/`.
SDK_FREE_PACKAGES = ("domain", "flow", "retrieval", "services", "send", "api")


def test_flow_and_domain_never_import_network_sdks():
    offenders = [
        f"{rel}: {m}"
        for rel, tree in _modules()
        if rel.split("/")[0] in SDK_FREE_PACKAGES
        for m in _imports(tree)
        if m.split(".")[0] in NETWORK_SDKS
    ]
    assert offenders == []
