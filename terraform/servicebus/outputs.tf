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

output "agent_token_send_connection_string" {
  value     = azurerm_servicebus_namespace_authorization_rule.agent_token_send.primary_connection_string
  sensitive = true
}

output "agent_token_listen_connection_string" {
  value     = azurerm_servicebus_namespace_authorization_rule.agent_token_listen.primary_connection_string
  sensitive = true
}
