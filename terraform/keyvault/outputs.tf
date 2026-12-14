output "vault_id" {
  value = azurerm_key_vault.instance.id
}

output "vault_uri" {
  value = azurerm_key_vault.instance.vault_uri
}

output "resource_group_name" {
  value = azurerm_resource_group.instance.name
}

output "dns_client_secret_id" {
  description = "Versionless ARM ID of velotime-dns-azure-client-secret, the scope of the DNS rotation identity's role."
  value       = azurerm_key_vault_secret.dns_client_secret.resource_versionless_id
}
