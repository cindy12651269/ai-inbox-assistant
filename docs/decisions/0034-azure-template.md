# ADR 0034: The Azure template

Date: 2026-12-30 · Status: accepted (plan approved by Cindy), built (task 2.18b, #34), not applied

## Context

2.18b asks for an Azure template that validates and is not applied. #33 will add one for AWS.

## Decisions

- **Terraform**, as for AWS: one tool and one kind of CI job.
- **The API and the database only.** No web app, gateway or worker.
- **CI runs `fmt -check`, `init -backend=false` and `validate`,** with no Azure account and no secret. The provider lock file is committed.
- **PostgreSQL has no public address** (a delegated subnet and a private DNS zone), and TLS is required.
- **The API logs in as `inbox_app`** (ADR 0025). A job run by hand holds the administrator's URL, runs the migrations and gives `inbox_app` its login.
- **Passwords have no default** and are `sensitive`. Terraform still writes them to its state.

## Limits

- `validate` proves that the files are consistent, not that Azure would accept them: names, sizes, regions, quotas and network rules are checked only by `plan` and `apply`.
- The administrator is not a superuser. Whether it has BYPASSRLS is not documented; the migrations do not need it on an empty database, but a later data migration must check what it sees (ADR 0025).
- `sslmode=require` encrypts and does not verify the server's certificate. The traffic stays in the private network.
