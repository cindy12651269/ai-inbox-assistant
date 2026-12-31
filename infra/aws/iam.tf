data "aws_caller_identity" "this" {}

locals {
  # What ECS may read for each task before it starts.
  task_secrets = {
    api     = ["app_url"]
    migrate = ["admin_url", "app_password"]
  }
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.this.account_id]
    }
  }
}

# Used by ECS to start a task: its own secrets, its own logs and the image. Not by the code.
resource "aws_iam_role" "execution" {
  for_each           = local.task_secrets
  name               = "${var.name}-${each.key}-execution"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "execution" {
  for_each = local.task_secrets

  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [for key in each.value : aws_secretsmanager_secret.this[key].arn]
  }

  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this[each.key].arn}:*"]
  }

  dynamic "statement" {
    for_each = var.ecr_repository_arn == null ? [] : [var.ecr_repository_arn]

    content {
      actions   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
      resources = [statement.value]
    }
  }

  dynamic "statement" {
    for_each = var.ecr_repository_arn == null ? [] : [1]

    content {
      actions   = ["ecr:GetAuthorizationToken"]
      resources = ["*"] # the action takes no resource
    }
  }
}

resource "aws_iam_role_policy" "execution" {
  for_each = local.task_secrets
  name     = "start-the-task"
  role     = aws_iam_role.execution[each.key].id
  policy   = data.aws_iam_policy_document.execution[each.key].json
}

# The role the code runs with. It has no policy: the application calls no AWS API.
resource "aws_iam_role" "task" {
  for_each           = local.task_secrets
  name               = "${var.name}-${each.key}-task"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}
