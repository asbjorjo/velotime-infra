output "login_server" {
  value = local.registry_login_server
}

# The agent repositories' AZURE_CLIENT_ID variable, by GitHub repository name.
output "push_client_ids" {
  value = { for name, identity in azurerm_user_assigned_identity.push : name => identity.client_id }
}

# The agent repositories' DEPLOY_EXAMPLES_URL variable (public container URL), by GitHub repository name.
output "examples_urls" {
  value = { for name, container in azurerm_storage_container.examples : name => container.url }
}
