locals {
  database = "${aws_db_instance.this.address}:${aws_db_instance.this.port}/${aws_db_instance.this.db_name}?sslmode=require"

  # urlencode() writes a space as "+", which a database URL reads as a plus sign.
  admin_password = replace(urlencode(var.admin_password), "+", "%20")
  app_password   = replace(urlencode(var.app_password), "+", "%20")

  secrets = {
    admin_url    = "postgresql://${aws_db_instance.this.username}:${local.admin_password}@${local.database}"
    app_url      = "postgresql://inbox_app:${local.app_password}@${local.database}"
    app_password = var.app_password
  }
}

# `for_each` over the names, not the values: a sensitive value cannot be an instance key.
resource "aws_secretsmanager_secret" "this" {
  for_each = toset(["admin_url", "app_url", "app_password"])
  name     = "${var.name}/${each.key}"
}

resource "aws_secretsmanager_secret_version" "this" {
  for_each      = aws_secretsmanager_secret.this
  secret_id     = each.value.id
  secret_string = local.secrets[each.key]
}
