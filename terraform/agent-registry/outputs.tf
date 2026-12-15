output "login_server" {
  value = var.enabled ? azurerm_container_registry.agents[0].login_server : null
}
