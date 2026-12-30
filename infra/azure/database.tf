resource "azurerm_postgresql_flexible_server" "this" {
  name                          = var.postgres_server_name
  location                      = azurerm_resource_group.this.location
  resource_group_name           = azurerm_resource_group.this.name
  version                       = "16"
  sku_name                      = "B_Standard_B1ms"
  storage_mb                    = 32768
  administrator_login           = "inbox_admin"
  administrator_password        = var.admin_password
  delegated_subnet_id           = azurerm_subnet.database.id
  private_dns_zone_id           = azurerm_private_dns_zone.database.id
  public_network_access_enabled = false

  depends_on = [azurerm_private_dns_zone_virtual_network_link.database]

  lifecycle {
    ignore_changes = [zone] # Azure picks one
  }
}

resource "azurerm_postgresql_flexible_server_database" "inbox" {
  name      = "inbox"
  server_id = azurerm_postgresql_flexible_server.this.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# Migration 0006 runs CREATE EXTENSION vector, which Azure allows only for listed extensions.
resource "azurerm_postgresql_flexible_server_configuration" "extensions" {
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.this.id
  value     = "VECTOR"
}

# The server's default, stated so that it cannot be turned off unnoticed.
resource "azurerm_postgresql_flexible_server_configuration" "tls" {
  name      = "require_secure_transport"
  server_id = azurerm_postgresql_flexible_server.this.id
  value     = "on"
}
