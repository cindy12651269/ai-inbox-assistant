output "load_balancer_dns_name" {
  description = "Point the certificate's name at this (a CNAME or an alias record)."
  value       = aws_lb.this.dns_name
}

# What `aws ecs run-task` needs for the migration (../README.md).
output "migration_run" {
  value = {
    cluster         = aws_ecs_cluster.this.name
    task_definition = aws_ecs_task_definition.migrate.arn
    subnets         = join(",", aws_subnet.app[*].id)
    security_group  = aws_security_group.migrate.id
  }
}
