"""Send isolation: only the send layer may reach a MailProvider's `send()` (ADR 0001, ADR 0007).

- No `.send(` call anywhere in `app/` outside the providers (`app/mail/`) and the send layer
  (`app/send/`).
- Only `mail`, `send` and `cli` may import `app.mail`; the API reaches providers through `app.send`.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
ALLOWED_MAIL_IMPORTERS = ("mail", "cli", "send")  # top-level packages under app/
ALLOWED_SEND_CALLERS = ("mail", "send")


def _modules():
    for path in APP.rglob("*.py"):
        rel = path.relative_to(APP)
        yield rel, ast.parse(path.read_text(), filename=str(path))


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


def _send_calls(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "send":
            yield node.lineno
        # getattr(provider, "send") would dodge the attribute check
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and any(isinstance(a, ast.Constant) and a.value == "send" for a in node.args)
        ):
            yield node.lineno


def test_only_allowed_packages_import_mail_providers():
    offenders = [
        str(rel)
        for rel, tree in _modules()
        if rel.parts[0] not in ALLOWED_MAIL_IMPORTERS
        and any(m == "app.mail" or m.startswith("app.mail.") for m in _imports(tree))
    ]
    assert offenders == []


def test_only_the_send_layer_calls_provider_send():
    calls = [
        f"{rel}:{line}"
        for rel, tree in _modules()
        if rel.parts[0] not in ALLOWED_SEND_CALLERS
        for line in _send_calls(tree)
    ]
    assert calls == []


def test_send_layer_calls_send_in_exactly_one_place():
    calls = [
        f"{rel}:{line}" for rel, tree in _modules() if rel.parts[0] == "send" for line in _send_calls(tree)
    ]
    assert len(calls) == 1 and calls[0].startswith("send/service.py:")


def test_architecture_check_catches_a_send_call():
    tree = ast.parse("def f(p, m):\n    p.send(m)\n    getattr(p, 'send')(m)\n")
    assert len(list(_send_calls(tree))) == 2


OCR_LIBRARIES = ("pytesseract", "pdf2image", "PIL", "reportlab")


def test_only_the_ocr_backends_and_the_generator_import_ocr_libraries():
    offenders = [
        f"{rel}: {m}"
        for rel, tree in _modules()
        if rel.parts[0] != "ocr" and str(rel) != "cli/make_documents.py"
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
        if rel.parts[0] in SDK_FREE_PACKAGES
        for m in _imports(tree)
        if m.split(".")[0] in NETWORK_SDKS
    ]
    assert offenders == []
