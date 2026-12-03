"""Send isolation: only the send layer may reach a MailProvider's `send()`.

Until task 1.5 adds `app/send/`, nothing outside the providers themselves and the CLI may import
`app.mail`, and no API module may call `.send(`.
"""

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
ALLOWED_MAIL_IMPORTERS = ("mail", "cli", "send")  # top-level packages under app/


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


def test_only_allowed_packages_import_mail_providers():
    offenders = [
        str(rel)
        for rel, tree in _modules()
        if rel.parts[0] not in ALLOWED_MAIL_IMPORTERS
        and any(m == "app.mail" or m.startswith("app.mail.") for m in _imports(tree))
    ]
    assert offenders == []


def test_api_modules_never_call_send():
    api_modules = [(rel, tree) for rel, tree in _modules() if rel.parts[0] in ("main.py", "api")]
    calls = [
        f"{rel}:{node.lineno}"
        for rel, tree in api_modules
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "send"
    ]
    assert calls == []
