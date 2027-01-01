# Stage 6 — Security

**Milestone:** Stage 6 — Security (see [`SPEC.md`](../../SPEC.md)) · **Project:** Stage 6 — Security

## Goal

Review and harden what the other stages built.

## Tasks

| Task | Issue | PR | Status |
|---|---|---|---|
| 6.1 Threat model | #134 | | Todo |
| 6.2 AI attack tests | #135 | | Todo |
| 6.3 CI security scans: dependencies, secrets, static analysis | #136 | #192 | Done |
| 6.4 Access control and API review | #137 | | Todo |
| 6.5 Secrets management and rotation | #138 | | Todo |
| 6.6 Detection and incident response | #139 | | Todo |

## Dev log

### 2027-01-01 — 6.3: CI security scans

pip-audit, `npm audit`, gitleaks over the whole history and CodeQL run on pull requests, on `main` and weekly; `scripts/security_scan.py` decides, with one list of exceptions in `security/exceptions.toml` ([ADR 0040](../decisions/0040-ci-security-scans.md)). Every action is pinned to a commit hash. Three findings are excepted: two in the history, neither a secret of ours, and a CodeQL false positive. `minimatch` (a dev tool of `web/`) was upgraded. Also, the open point of #154: an audit actor of exactly `reviewer:<uuid>` is stored as it is; every other actor is still masked. Tests: `test_security_scan.py`, `test_audit.py`. No migration.
