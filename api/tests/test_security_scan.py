"""The rules of the CI security scans (scripts/security_scan.py, ADR 0040)."""

import importlib.util
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("security_scan", ROOT / "scripts" / "security_scan.py")
scan = importlib.util.module_from_spec(_spec)
sys.modules["security_scan"] = scan
_spec.loader.exec_module(scan)

TODAY = date(2027, 1, 1)
ENTRY = """
[[exception]]
scan = "dependencies"
id = "GHSA-aaaa-bbbb-cccc"
reason = "no fix yet, and the function is not used"
owner = "someone"
expires = 2027-02-01
"""


def test_an_exception_counts_through_its_last_day():
    assert len(scan.load_exceptions(ENTRY, date(2027, 2, 1))) == 1
    with pytest.raises(scan.ScanError, match="expired"):
        scan.load_exceptions(ENTRY, date(2027, 2, 2))


@pytest.mark.parametrize(
    "text",
    [
        *(re.sub(rf"(?m)^{key} = .*\n", "", ENTRY) for key in ("scan", "id", "reason", "owner", "expires")),
        ENTRY.replace('"someone"', '" "'),
        ENTRY.replace("2027-02-01", '"2027-02-01"'),
        ENTRY.replace("2027-02-01", "2028-02-01"),  # longer than a year
        ENTRY.replace('"dependencies"', '"all"'),
        ENTRY + ENTRY,
        ENTRY + 'extra = "x"\n',
        "[allow]\nall = true\n",
        "not toml",
    ],
)
def test_a_bad_exceptions_file_fails(text):
    with pytest.raises(scan.ScanError):
        scan.load_exceptions(text, TODAY)


def _npm(severity, name="left"):
    advisory = {
        "url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
        "name": name,
        "severity": severity,
    }
    return {"vulnerabilities": {name: {"via": [advisory]}, "parent": {"via": [name]}}}


NO_NPM = {"vulnerabilities": {}}


@pytest.mark.parametrize(
    ("severity", "fails"),
    [("critical", True), ("high", True), (None, True), ("moderate", False), ("low", False)],
)
def test_only_high_and_critical_in_what_ships_fail(severity, fails):
    shipped = scan._merge(scan.npm_found(_npm(severity)), scan.npm_found(_npm(severity)))
    assert [f.fails for f in shipped] == [fails]  # once, though both reports have it
    dev_only = scan._merge(scan.npm_found(NO_NPM), scan.npm_found(_npm(severity)))
    assert [f.fails for f in dev_only] == [False]


def test_an_exception_covers_its_own_scan_and_id_only():
    allowed = scan.load_exceptions(ENTRY, TODAY)
    found = scan.npm_found(_npm("high"))
    assert scan.split(found, allowed) == ([], found, [])
    other = [scan.Found("secrets", "GHSA-aaaa-bbbb-cccc", "x", "critical")]
    assert scan.split(other, allowed) == (other, [], [])


def test_pip_findings_are_known_by_every_alias():
    vuln = {"id": "CVE-2026-1", "aliases": ["GHSA-aaaa-bbbb-cccc"]}
    report = {
        "dependencies": [
            {"name": "ai-inbox-api", "skip_reason": "not on PyPI"},
            {"name": "lib", "version": "1.0", "vulns": [vuln, vuln]},
        ]
    }
    found = scan.pip_found(report, lambda names: "high")
    assert len(found) == 1  # once, though two databases list it
    assert (found[0].id, found[0].where, found[0].fails) == ("GHSA-aaaa-bbbb-cccc", "lib 1.0", True)
    by_cve = scan.load_exceptions(ENTRY.replace("GHSA-aaaa-bbbb-cccc", "CVE-2026-1"), TODAY)
    assert scan.split(found, by_cve)[0] == []


def _sarif(path, score):
    place = {"artifactLocation": {"uri": path}, "region": {"startLine": 7}}
    result = {
        "ruleId": "py/x",
        "message": {"text": "details to hide"},
        "locations": [{"physicalLocation": place}],
        "partialFingerprints": {"primaryLocationLineHash": "abc:1"},
    }
    rules = [{"id": "py/x", "properties": {"security-severity": score} if score else {}}]
    return {"runs": [{"tool": {"driver": {}, "extensions": [{"rules": rules}]}, "results": [result]}]}


@pytest.mark.parametrize(
    ("path", "score", "fails"),
    [
        ("api/app/x.py", "7.0", True),
        ("api/app/x.py", None, True),
        ("api/app/x.py", "6.9", False),
        ("api/tests/x.py", "9.8", False),
        ("web/e2e/x.ts", "9.8", False),
        ("gateway/src/latest/x.ts", "9.8", True),
    ],
)
def test_code_findings(path, score, fails):
    [found] = scan.code_found(_sarif(path, score))
    assert (found.id, found.where, found.fails) == (f"py/x:{path}:abc:1", f"{path}:7", fails)


@pytest.mark.parametrize(
    ("read", "report"),
    [
        (scan.npm_found, {"error": {"code": "ENOTFOUND"}}),
        (scan.npm_found, []),
        (lambda r: scan.pip_found(r, str), {"dependencies": []}),
        (lambda r: scan.pip_found(r, str), {"dependencies": [{"name": "lib", "skip_reason": "?"}]}),
        (scan.secrets_found, None),
        (scan.code_found, {"runs": []}),
    ],
)
def test_a_report_without_a_result_fails(read, report):
    with pytest.raises(scan.ScanError):
        read(report)


def test_a_found_secret_fails_and_is_never_printed(tmp_path, capsys):
    report = tmp_path / "r.json"
    leak = {"Fingerprint": "c:f:r:1", "File": "f", "Commit": "c" * 40, "RuleID": "r", "Secret": "S3CRET"}
    report.write_text(json.dumps([{**leak, "Match": "key=S3CRET"}]))
    assert scan.main(["secrets", str(report)]) == 1
    out = capsys.readouterr().out
    assert "FAIL: critical: f in cccccccccc: r [c:f:r:1]" in out and "S3CRET" not in out
    report.write_text("[]")
    assert scan.main(["secrets", str(report)]) == 0
    assert scan.main(["secrets", str(tmp_path / "missing.json")]) == 1


def test_a_second_exceptions_list_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    assert scan.main(["exceptions"]) == 0
    (tmp_path / ".gitleaksignore").touch()
    assert scan.main(["exceptions"]) == 1


def test_every_action_is_pinned_and_every_workflow_limits_its_token():
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = path.read_text()
        used = re.findall(r"uses:\s*(\S+)", text)
        assert used and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", u) for u in used), path.name
        assert re.search(r"(?m)^permissions:", text), path.name
