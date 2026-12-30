locals {
  database = "${azurerm_postgresql_flexible_server.this.fqdn}:5432/${azurerm_postgresql_flexible_server_database.inbox.name}?sslmode=require"

  # urlencode() writes a space as "+", which a database URL reads as a plus sign.
  admin_password = replace(urlencode(var.admin_password), "+", "%20")
  app_password   = replace(urlencode(var.app_password), "+", "%20")

  admin_url = "postgresql://${azurerm_postgresql_flexible_server.this.administrator_login}:${local.admin_password}@${local.database}"
  app_url   = "postgresql://inbox_app:${local.app_password}@${local.database}"
}

resource "azurerm_resource_group" "this" {
  name     = "${var.name}-rg"
  location = var.location
}

resource "azurerm_log_analytics_workspace" "this" {
  name                = "${var.name}-logs"
  location            = azurerm_resource_group.this.location
  resource_group_name = azurerm_resource_group.this.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
}

resource "azurerm_container_app_environment" "this" {
  name                       = "${var.name}-env"
  location                   = azurerm_resource_group.this.location
  resource_group_name        = azurerm_resource_group.this.name
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id
  infrastructure_subnet_id   = azurerm_subnet.apps.id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

# Run by hand, before the API and after each new image. The only holder of the admin's URL.
resource "azurerm_container_app_job" "migrate" {
  name                         = "${var.name}-migrate"
  location                     = azurerm_resource_group.this.location
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 600
  replica_retry_limit          = 0

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  secret {
    name  = "admin-url"
    value = local.admin_url
  }

  secret {
    name  = "app-password"
    value = var.app_password
  }

  template {
    container {
      name    = "migrate"
      image   = var.migration_image
      cpu     = 0.5
      memory  = "1Gi"
      command = ["sh", "-c", file("${path.module}/migrate.sh")]

      env {
        name        = "MIGRATION_DATABASE_URL"
        secret_name = "admin-url"
      }

      env {
        name        = "APP_DB_PASSWORD"
        secret_name = "app-password"
      }
    }
  }

  depends_on = [
    azurerm_postgresql_flexible_server_configuration.extensions,
    azurerm_postgresql_flexible_server_configuration.tls,
  ]
}

resource "azurerm_container_app" "api" {
  name                         = "${var.name}-api"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  workload_profile_name        = "Consumption"
  revision_mode                = "Single"

  secret {
    name  = "database-url"
    value = local.app_url
  }

  ingress {
    external_enabled           = true
    allow_insecure_connections = false
    target_port                = 8000

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "api"
      image  = var.image
      cpu    = 0.5
      memory = "1Gi"

      # production: the app refuses a database role that row level security would not hold back.
      env {
        name  = "APP_ENV"
        value = "production"
      }

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }

      env {
        name  = "SUPABASE_URL"
        value = var.supabase_url
      }

      env {
        name  = "PORT"
        value = "8000"
      }

      env {
        name  = "LLM_PROVIDER"
        value = "baseline"
      }

      env {
        name  = "EMBEDDING_PROVIDER"
        value = "baseline"
      }

      liveness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8000
      }
    }
  }

  depends_on = [azurerm_postgresql_flexible_server_configuration.tls]
}
