output "tenant_id" {
  value = data.azurerm_client_config.current.tenant_id
}

output "subscription_id" {
  value = data.azurerm_client_config.current.subscription_id
}

output "resource_group_name" {
  value = var.dns_resource_group_name
}

output "client_id" {
  value = azuread_application.dns.client_id
}

output "application_object_id" {
  description = "Object ID of the DNS application: the rotation environment's DNS_APP_OBJECT_ID variable."
  value       = azuread_application.dns.object_id
}

output "rotation_client_id" {
  description = "Client ID of the rotation identity: the rotation environment's AZURE_CLIENT_ID variable."
  value       = azurerm_user_assigned_identity.rotation.client_id
}

output "rotation_principal_id" {
  description = "Service principal object ID of the rotation identity, for the one-time Microsoft Graph permission grant."
  value       = azurerm_user_assigned_identity.rotation.principal_id
}
