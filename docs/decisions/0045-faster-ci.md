# ADR 0045: Faster CI, with every check kept

Date: 2027-01-02 · Status: accepted

## Context

A pull request waited 8 to 9 minutes, and `pytest` in the job `api` was nearly all of it (411 to 539 s). Each of the 521 tests that run on Postgres emptied the database and ran all migrations first. The next slowest job, the browser tests, took under 3 minutes. Only free runners are used.

## Decisions

- **Migrate once, then copy.** The first Postgres test of a process migrates a template database; each test gets a fresh `CREATE DATABASE ... TEMPLATE` of it (`migrated_db` in `api/tests/conftest.py`). Both are named after the test database and dropped again. `test_pg_copies.py` compares a copy with a really migrated database: policies, grants, default privileges, owners, the function, constraints and indexes.
- **The real way stays** for the tests of the migrations and of the role `inbox_app`: they empty the test database and migrate it, or carry the marker `real_migrations`.
- **Four parallel jobs for the API tests,** each with its own Postgres server, because the role `inbox_app` and its password belong to a whole server. `scripts/split_tests.py` finds the files on disk and balances them with the times in `api/tests/durations.json`. A new file runs without being listed anywhere.
- **`api` stays the required check.** It is now a last job that passes only if every part succeeded.
- **The browser tests run in two jobs,** each with its own database, API and web server.
- **The test databases are in memory** (`--tmpfs`).
- **Cached:** pip's downloads and the Playwright browser. Not cached: the installed packages, which could hide that a new release breaks something.
- **A new commit on a pull request cancels the older run.** Runs on `main` are never cancelled, because Render waits for them.

## Result

| | Before (5 runs) | After (caches filled) |
|---|---|---|
| CI of a pull request | 467–604 s | 142 s |
| API tests | 465–602 s | 112–127 s, four jobs |
| Browser tests | 135–175 s | 135 and 141 s, two jobs |
| Extension | 110–130 s | 80 s |

The same tests run as before.

## Considered, and not done

- **One web build shared by the jobs:** it takes about 10 s, and waiting for another job would take longer.
- **`pytest-xdist`:** the processes would share one server, and so one `inbox_app`.
- **More parts:** about 50 s of each job is setup, and a free account runs 20 jobs at once. One push now starts 18.

## Keeping it fast

When the parts drift apart, download the reports of a green run and record them:

```bash
gh run download <run id> -p 'api-tests-*' -D /tmp/reports
python scripts/split_tests.py record /tmp/reports/*/report.xml
```
