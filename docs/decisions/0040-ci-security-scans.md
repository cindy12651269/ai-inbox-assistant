# ADR 0040: Security scans in CI, and one list of exceptions

Date: 2027-01-01 · Status: accepted (task 6.3, #136)

## Context

Vulnerable dependencies, committed secrets and unsafe code should be found before a merge. The repository is public, so the logs are too. Only free tools, and no new account.

## Decisions

- **`.github/workflows/security.yml`** runs on pull requests, on `main` and every Monday, since advisories appear without a change here.
- **The scanners only write reports; `scripts/security_scan.py` decides.** So one set of rules and one list of exceptions covers all of them. A missing, broken or empty report fails.

| Scan | Tool | Fails on |
|---|---|---|
| Dependencies | pip-audit for `api/`, `npm audit` for `web/`, `gateway/` and `mcp/` | high, critical or unknown severity in what ships |
| Secrets | gitleaks, the whole history of every branch | any finding |
| Code | CodeQL `security-extended`: Python, TypeScript, workflows | high, critical or unknown severity in what ships |

- **What ships:** the packages that the Dockerfile installs, and the npm packages that `--omit=dev` keeps. For code, everything but tests, `evals/`, `scripts/` and tool configuration. The rest is reported and does not fail.
- **Severity of Python advisories** comes from osv.dev, because pip-audit gives none. If nobody states one, it counts as high.
- **CodeQL** was chosen over Semgrep: it is free for public repositories, needs no account or build, follows data from a request to where it is used, and its alerts are visible only to people with write access.
- **gitleaks is the downloaded program**, checked against a fixed SHA-256, and not its action, which needs a licence for organizations. `--remerge-diff` adds what was typed while resolving a merge, which `git log -p` leaves out. Values are cut out of the report.
- **Least access.** Every action in every workflow is pinned to a commit hash (a test checks it), tokens start with no permissions, and only CodeQL's job may write, and only security events.

## Exceptions

All in `security/exceptions.toml`, each with the scan, the id that the log prints, a reason, an owner and the last valid day.

- An expired or incomplete entry fails every scan. A year is the longest.
- High and critical findings are fixed if a small upgrade does it. An exception is for a false positive, or for a finding with no fix that cannot be reached here; the reason says which.
- **A real secret never gets an exception:** revoke it first, then decide about the history.
- An exception for code names the rule, the file and the hash of the line, so a second finding in that file still fails.
- gitleaks' own ignore file and `gitleaks:allow` comments are refused or ignored. Dismissing a CodeQL alert on GitHub does not change the result.

## Reporting

The log of a run names the rule and the place, never the matched text or how to use it. Details of an unfixed problem in the running demo belong in a private security advisory, not in an issue.

## Not covered

- Packages of the base images, and the Terraform templates, which are never applied.
- The Python packages have lower bounds and no lock file: a scan looks at what would be installed today, not at what the demo installed when it was last built.
- The scans are not required checks on `main` yet; that is a repository setting.
