output "namespace_id" {
  value = azurerm_servicebus_namespace.instance.id
}

output "runtime_connection_string" {
  value     = var.create_access_rules ? azurerm_servicebus_namespace_authorization_rule.runtime[0].primary_connection_string : null
  sensitive = true
}

output "management_connection_string" {
  value     = var.create_access_rules ? azurerm_servicebus_namespace_authorization_rule.management[0].primary_connection_string : null
  sensitive = true
}
