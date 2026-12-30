# infra

Templates that are validated in CI and **not applied**. No Azure or AWS resource exists for this project.

## azure/

Terraform for the API on Azure Container Apps with Azure Database for PostgreSQL ([ADR 0034](../docs/decisions/0034-azure-template.md)). The AWS template is task 2.18 (planned).

Check it without an account:

```bash
cd infra/azure
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
```

### The state holds the secrets

**Terraform writes both database passwords to its state in plain text**, and a saved plan file holds them too. **Never commit a state file, a plan file or a `*.tfvars` file** (`.gitignore` lists them). If the template is ever applied, keep the state in a private, encrypted backend.

### If it is ever applied

It is not a free setup: the database server, the logs and the private network can be billed.

1. Build `api/Dockerfile` and push it, under a tag used only once, to a registry that Azure can pull without a password. Set `image` and `migration_image` to it.
2. Pass the passwords as environment variables (`TF_VAR_admin_password`, `TF_VAR_app_password`), typed with `read -rs`, never in a file. The other variables are in `variables.tf`.
3. `terraform apply`. The API does not start yet: `inbox_app` cannot log in. Azure may report this as a failed app; this was never tried.
4. Run the migration job (`az containerapp job start`, with the `migration_job` output) and wait for it to succeed. It runs the migrations as the administrator and gives `inbox_app` its login.
5. The API restarts and serves. It refuses any role that row level security would not hold back.
To upgrade: change `migration_image` only and apply, run the job, then change `image` and apply.

Not included: the web app, the gateway, the worker, a mailbox, a real model (the API runs the offline baselines), and a place to run `app.cli.create_org`. A user can make their own org; adding a member to an existing one needs the administrator's URL inside the virtual network, which the template gives to the migration job only.
