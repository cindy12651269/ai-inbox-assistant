output "api_url" {
  value = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "migration_job" {
  value = azurerm_container_app_job.migrate.name
}
