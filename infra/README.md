# infra

Templates that are validated in CI and **not applied**. No Azure or AWS resource exists for this project.

## azure/

Terraform for the API on Azure Container Apps with Azure Database for PostgreSQL ([ADR 0034](../docs/decisions/0034-azure-template.md)).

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

## aws/

Terraform for the API on ECS Fargate behind an Application Load Balancer, with RDS for PostgreSQL 16 and pgvector ([ADR 0038](../docs/decisions/0038-aws-template.md)). Same scope as `azure/`: the API, the database and a migration task.

Check it without an account:

```bash
cd infra/aws
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
```

### The state holds the secrets

**Terraform writes both database passwords to its state in plain text**, and a saved plan file holds them too. **Never commit a state file, a plan file or a `*.tfvars` file** (`.gitignore` lists them). If the template is ever applied, keep the state in a private, encrypted backend.

### What would cost money

It is not a free setup. These are billed for as long as they exist, used or not:

- the **NAT gateway** (by the hour and by the gigabyte) and its public IPv4 address;
- the **Application Load Balancer** (by the hour and by use) and its public IPv4 addresses;
- **RDS** (the instance, its storage, and backups or the final snapshot beyond the free allowance);
- the **Fargate** task, which does not scale to zero.

Smaller: Secrets Manager (per secret per month), CloudWatch Logs, ECR storage and data transfer. Check the current prices and your account's free tier before any `apply`.

### If it is ever applied

1. Build the image for the task's processor (`docker build --platform linux/amd64 api`) and push it, under a tag used only once, to ECR (set `ecr_repository_arn`) or to a public registry. Set `image` and `migration_image` to it.
2. Request a certificate in ACM, in the same region, for a name you control, and set `certificate_arn`.
3. Pass the passwords as environment variables (`TF_VAR_admin_password`, `TF_VAR_app_password`), typed with `read -rs`, never in a file. The other variables are in `variables.tf`.
4. `terraform apply`. The API does not start yet: `inbox_app` cannot log in, and ECS keeps restarting the task.
5. Run the migration task with the `migration_run` output and wait for it to stop with exit code 0 (its log is in `/<name>/migrate`):

   ```bash
   aws ecs run-task --cluster <cluster> --task-definition <task_definition> --launch-type FARGATE \
     --network-configuration 'awsvpcConfiguration={subnets=[<subnets>],securityGroups=[<security_group>],assignPublicIp=DISABLED}'
   ```

6. Point your name at `load_balancer_dns_name`. The API serves over HTTPS once a task passes `/health`.

To upgrade: change `migration_image` only and apply, run the migration task, then change `image` and apply.

To remove it: set `deletion_protection = false` in `database.tf` and apply first. A final snapshot is kept, and Secrets Manager holds a deleted secret for 30 days, so the same `name` cannot be reused until then.

Not included: the web app, the gateway, the worker, a mailbox, a real model (the API runs the offline baselines), autoscaling, and a place to run `app.cli.create_org`. A user can make their own org; adding a member to an existing one needs the master user's URL inside the VPC, which the template gives to the migration task only.
