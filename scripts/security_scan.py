#!/usr/bin/env python3
"""Decide whether a security scan passes (task 6.3, ADR 0040). Used by .github/workflows/security.yml.

  security_scan.py exceptions                        only check security/exceptions.toml
  security_scan.py pip     SHIPPED.json ALL.json     pip-audit reports, without and with the dev tools
  security_scan.py npm     SHIPPED.json ALL.json     npm audit reports, with --omit=dev and without
  security_scan.py secrets REPORT.json               a gitleaks report
  security_scan.py code    DIR                       a folder of SARIF files from CodeQL

The scanners only write reports; the rules are here. A missing, broken or empty report fails. The log
is public, so it names the rule and the place of a finding, never its text.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS = ROOT / "security" / "exceptions.toml"
SCANS = ("dependencies", "secrets", "code")
MAX_LIFE = timedelta(days=366)
FAILING = ("high", "critical", "unknown")  # a severity nobody states is not taken for a low one
# gitleaks would obey these files, and then there would be a second place for exceptions.
OTHER_LISTS = (".gitleaksignore", ".gitleaks.toml")
NOT_SHIPPED = re.compile(r"(^|/)(tests?|e2e)/|^evals/|^scripts/|\.config\.(ts|mjs|mts)$")


class ScanError(Exception):
    """The scan cannot be trusted: a bad exceptions file or an unusable report."""


@dataclass(frozen=True)
class Found:
    scan: str
    id: str  # what an exception names
    where: str
    severity: str
    ships: bool = True
    aliases: frozenset[str] = field(default_factory=frozenset)

    @property
    def fails(self) -> bool:
        return self.ships and self.severity in FAILING


@dataclass(frozen=True)
class Allowed:
    scan: str
    id: str
    reason: str
    owner: str
    expires: date


def load_exceptions(text: str, today: date) -> list[Allowed]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ScanError(f"the exceptions file is not valid TOML: {exc}") from None
    if set(data) - {"exception"}:
        raise ScanError("the exceptions file may hold only [[exception]] entries")
    out: list[Allowed] = []
    for number, entry in enumerate(data.get("exception", []), 1):
        name = f"exception {number}"
        if set(entry) != {"scan", "id", "reason", "owner", "expires"}:
            raise ScanError(f"{name} needs exactly scan, id, reason, owner and expires")
        if type(entry["expires"]) is not date:
            raise ScanError(f"{name}: expires must be a date, such as 2027-06-30, without quotes")
        for key in ("scan", "id", "reason", "owner"):
            if not isinstance(entry[key], str) or not entry[key].strip():
                raise ScanError(f"{name}: {key} is empty")
        allowed = Allowed(**entry)
        if allowed.scan not in SCANS:
            raise ScanError(f"{name}: scan must be one of {', '.join(SCANS)}")
        if allowed.expires < today:
            raise ScanError(f"{name} ({allowed.id}) expired on {allowed.expires}: fix it or decide again")
        if allowed.expires > today + MAX_LIFE:
            raise ScanError(f"{name} ({allowed.id}) lasts longer than a year")
        if any((a.scan, a.id) == (allowed.scan, allowed.id) for a in out):
            raise ScanError(f"{name} ({allowed.id}) is there twice")
        out.append(allowed)
    return out


def split(found: Iterable[Found], allowed: list[Allowed]) -> tuple[list[Found], list[Found], list[Found]]:
    """(failing, excepted, only reported)"""
    failing, excepted, reported = [], [], []
    for f in found:
        names = {f.id, *f.aliases}
        if not f.fails:
            reported.append(f)
        elif any(a.scan == f.scan and a.id in names for a in allowed):
            excepted.append(f)
        else:
            failing.append(f)
    return failing, excepted, reported


def _merge(shipped: list[Found], everything: list[Found]) -> list[Found]:
    ships = {(f.id, f.where) for f in shipped}
    rest = [f for f in everything if (f.id, f.where) not in ships]
    return shipped + [Found(f.scan, f.id, f.where, f.severity, False, f.aliases) for f in rest]


def pip_found(report: Any, severity: Callable[[list[str]], str]) -> list[Found]:
    packages = report.get("dependencies") if isinstance(report, dict) else None
    if not packages:
        raise ScanError("the pip-audit report lists no packages")
    out: dict[tuple[str, str], Found] = {}  # one advisory can come from two databases
    for package in packages:
        if "skip_reason" in package:
            if package["name"] != "ai-inbox-api":  # this project itself is not on PyPI
                raise ScanError(f"pip-audit skipped {package['name']}")
            continue
        for vuln in package["vulns"]:
            names = [vuln["id"], *vuln.get("aliases", [])]
            best = next((n for n in names if n.startswith("GHSA-")), vuln["id"])
            where = f"{package['name']} {package['version']}"
            if (best, where) not in out:
                out[best, where] = Found(
                    "dependencies", best, where, severity(names), aliases=frozenset(names)
                )
    return list(out.values())


def npm_found(report: Any) -> list[Found]:
    if not isinstance(report, dict) or "error" in report or "vulnerabilities" not in report:
        raise ScanError("npm audit gave no result")
    out: dict[tuple[str, str], Found] = {}
    for package in report["vulnerabilities"].values():
        for via in package["via"]:
            if isinstance(via, dict):  # a string names another package in this same report
                name = str(via["url"]).rstrip("/").rsplit("/", 1)[-1]
                severity = str(via.get("severity") or "unknown")
                out[name, via["name"]] = Found("dependencies", name, via["name"], severity)
    return list(out.values())


def secrets_found(report: Any) -> list[Found]:
    if not isinstance(report, list):
        raise ScanError("gitleaks gave no result")
    return [
        Found("secrets", r["Fingerprint"], f"{r['File']} in {r['Commit'][:10]}: {r['RuleID']}", "critical")
        for r in report
    ]


def code_found(sarif: Any) -> list[Found]:
    """CodeQL's own scale: a security-severity of 7.0 or more is high. An exception names the rule, the
    file and the hash of the line, so that a second finding in the same file is not covered by it."""
    if not isinstance(sarif, dict) or not sarif.get("runs"):
        raise ScanError("the SARIF file holds no run")
    out = []
    for run in sarif["runs"]:
        tool = run["tool"]
        rules = {
            rule["id"]: rule.get("properties", {})
            for part in (tool["driver"], *tool.get("extensions", []))
            for rule in part.get("rules", [])
        }
        for result in run.get("results", []):
            rule = result.get("ruleId") or result["rule"]["id"]
            place = result["locations"][0]["physicalLocation"]
            path = place["artifactLocation"]["uri"]
            line = place.get("region", {}).get("startLine", 0)
            mark = result.get("partialFingerprints", {}).get("primaryLocationLineHash", "no-hash")
            score = rules.get(rule, {}).get("security-severity")
            severity = "unknown" if score is None else "high" if float(score) >= 7 else "medium"
            ships = not NOT_SHIPPED.search(path)
            out.append(Found("code", f"{rule}:{path}:{mark}", f"{path}:{line}", severity, ships))
    return out


def osv_severity(names: list[str]) -> str:
    """The severity GitHub's reviewers gave, from osv.dev. pip-audit does not report one."""
    for name in sorted(names, key=lambda n: not n.startswith("GHSA-")):
        if not re.fullmatch(r"[A-Za-z0-9-]+", name):
            continue
        try:
            with urllib.request.urlopen(f"https://api.osv.dev/v1/vulns/{name}", timeout=20) as answer:
                stated = json.load(answer).get("database_specific", {}).get("severity")
        except (OSError, ValueError):
            continue
        if stated:
            return "medium" if stated.lower() == "moderate" else stated.lower()
    return "unknown"


def _read(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise ScanError(f"{path} is missing or is not JSON") from None


def collect(kind: str, paths: list[str]) -> list[Found]:
    if kind == "exceptions" and not paths:
        return []
    if kind == "pip" and len(paths) == 2:
        shipped, everything = (pip_found(_read(p), osv_severity) for p in paths)
        return _merge(shipped, everything)
    if kind == "npm" and len(paths) == 2:
        shipped, everything = (npm_found(_read(p)) for p in paths)
        return _merge(shipped, everything)
    if kind == "secrets" and len(paths) == 1:
        return secrets_found(_read(paths[0]))
    if kind == "code" and len(paths) == 1:
        files = sorted(Path(paths[0]).rglob("*.sarif"))
        if not files:
            raise ScanError("CodeQL wrote no SARIF file")
        return [f for file in files for f in code_found(_read(str(file)))]
    raise ScanError(f"usage: {__doc__}")


def main(args: list[str]) -> int:
    try:
        for name in OTHER_LISTS:
            if (ROOT / name).exists():
                raise ScanError(f"{name} is not used here: exceptions go in security/exceptions.toml")
        allowed = load_exceptions(EXCEPTIONS.read_text(), datetime.now(UTC).date())
        failing, excepted, reported = split(collect(args[0] if args else "", args[1:]), allowed)
    except ScanError as exc:
        print(f"FAIL: {exc}")
        return 1
    for title, items in (("FAIL", failing), ("excepted", excepted), ("report only", reported)):
        for f in items:
            print(f"{title}: {f.severity}{'' if f.ships else ', not shipped'}: {f.where} [{f.id}]")
    print(f"{len(failing)} failing, {len(excepted)} excepted, {len(reported)} reported only")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
