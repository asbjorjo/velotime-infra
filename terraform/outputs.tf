output "keyvault_uri" {
  value = module.keyvault.vault_uri
}

# Variables of the <environment>-dns-rotation GitHub environment (README "DNS service principal").
output "dns_app_object_id" {
  value = module.dns_identity.application_object_id
}

output "dns_rotation_client_id" {
  value = module.dns_identity.rotation_client_id
}

output "dns_rotation_principal_id" {
  value = module.dns_identity.rotation_principal_id
}

# AZURE_CLIENT_ID for each agent repository's push job (production only).
output "agent_registry_push_client_ids" {
  value = module.agent_registry.push_client_ids
}

# DEPLOY_EXAMPLES_URL for each agent repository's push job (production only).
output "agent_registry_examples_urls" {
  value = module.agent_registry.examples_urls
}
