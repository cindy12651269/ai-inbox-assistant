# ADR 0038: The AWS template

Date: 2026-12-31 · Status: accepted, built (task 2.18, #33), not applied

## Context

2.18 asks for an AWS template that validates and is not applied. ADR 0034 set the shape for Azure.

## Decisions

- **As ADR 0034:** Terraform, the API and the database only, a migration task run by hand with the master user's URL, the API logging in as `inbox_app`, passwords with no default, CI running `fmt`, `init -backend=false` and `validate` with no account or secret, and the provider lock file committed (macOS and Linux).
- **ECS Fargate in private subnets behind an Application Load Balancer.** HTTPS only, with a certificate ARN as a variable; port 80 is closed. Outbound goes through one NAT gateway. Public tasks with no NAT gateway would cost less and give each task a public address; not chosen.
- **RDS PostgreSQL 16** in subnets with no route out, no public address, storage encrypted, `rds.force_ssl`, deletion protection and a final snapshot.
- **Secrets Manager** holds both URLs and the app password. Each task's execution role reads only its own secrets and writes only its own logs. The task roles have no policy.
- **Security groups** open only load balancer → API → database and migration task → database; the tasks may also connect out on 443.
- **`migrate.sh` is copied from `azure/`,** so that each folder stands alone.

## Limits of "validate"

- `validate` proves that the files are consistent with the provider's schema, not that AWS would accept them: names, instance classes and engine versions in a region, quotas, IAM permissions, the certificate and the variables' value checks are only tried by `plan` and `apply`.
- Nothing was run on AWS. That `inbox_app` can be given its login by the RDS master user, that the migrations run as that user, and that the tasks reach Secrets Manager and the registry are expected, not observed.
- `sslmode=require` encrypts and does not verify the server's certificate. The traffic stays in the VPC.
- The master user is not a superuser. The migrations do not need one on an empty database; a later data migration must check what it sees (ADR 0025).
- Single zone for the database and the NAT gateway, and one API task: no high availability.
