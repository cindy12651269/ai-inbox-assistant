resource "aws_ecs_cluster" "this" {
  name = var.name
}

resource "aws_cloudwatch_log_group" "this" {
  for_each          = local.task_secrets
  name              = "/${var.name}/${each.key}"
  retention_in_days = 30
}

locals {
  logs = {
    for key, group in aws_cloudwatch_log_group.this : key => {
      logDriver = "awslogs"
      options = {
        awslogs-group         = group.name
        awslogs-region        = var.region
        awslogs-stream-prefix = key
      }
    }
  }
}

# Run by hand, before the API serves and after each new image. The only holder of the admin's URL.
resource "aws_ecs_task_definition" "migrate" {
  family                   = "${var.name}-migrate"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution["migrate"].arn
  task_role_arn            = aws_iam_role.task["migrate"].arn

  container_definitions = jsonencode([{
    name             = "migrate"
    image            = var.migration_image
    essential        = true
    command          = ["sh", "-c", file("${path.module}/migrate.sh")]
    logConfiguration = local.logs["migrate"]
    secrets = [
      { name = "MIGRATION_DATABASE_URL", valueFrom = aws_secretsmanager_secret.this["admin_url"].arn },
      { name = "APP_DB_PASSWORD", valueFrom = aws_secretsmanager_secret.this["app_password"].arn },
    ]
  }])
}

resource "aws_ecs_task_definition" "api" {
  family                   = "${var.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution["api"].arn
  task_role_arn            = aws_iam_role.task["api"].arn

  container_definitions = jsonencode([{
    name             = "api"
    image            = var.image
    essential        = true
    portMappings     = [{ containerPort = 8000, protocol = "tcp" }]
    logConfiguration = local.logs["api"]
    environment = [
      # production: the app refuses a database role that row level security would not hold back.
      { name = "APP_ENV", value = "production" },
      { name = "SUPABASE_URL", value = var.supabase_url },
      { name = "PORT", value = "8000" },
      { name = "LLM_PROVIDER", value = "baseline" },
      { name = "EMBEDDING_PROVIDER", value = "baseline" },
    ]
    secrets = [{ name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.this["app_url"].arn }]
  }])
}

# Fargate does not scale to zero: the task is billed for as long as the service exists.
resource "aws_ecs_service" "api" {
  name            = "${var.name}-api"
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.api.arn
  desired_count   = 1
  launch_type     = "FARGATE"

  health_check_grace_period_seconds = 60

  network_configuration {
    subnets          = aws_subnet.app[*].id
    security_groups  = [aws_security_group.api.id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }

  depends_on = [
    aws_lb_listener.https,
    aws_iam_role_policy.execution,
    aws_secretsmanager_secret_version.this,
    aws_route_table_association.app,
  ]
}
