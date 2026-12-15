# The agent image registry (VeloTimer docs/agent-registry-access-plan.md). Operators who run a timing agent pull its
# image with their installation's own pull-only login, which admins issue and revoke on the installation's Agent access
# tab. The Timing API creates those logins (registry tokens on the agents-pull scope map) with its Keycloak-brokered
# managed identity, which gets a custom role on this registry only. The registry holds agent images and nothing the
# cluster runs. Nothing is created unless enabled.

locals {
  count = var.enabled ? 1 : 0

  # Alphanumeric only, globally unique: velotimeproductionagents.azurecr.io.
  registry_name = "velotime${replace(var.basename, "-", "")}agents"
}

resource "azurerm_container_registry" "agents" {
  count = local.count

  name                   = local.registry_name
  location               = var.location
  resource_group_name    = var.resource_group_name
  sku                    = "Basic"
  admin_enabled          = false
  anonymous_pull_enabled = false

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }
}

# Every installation login uses this map: pull and list tags, nothing else. The Timing API names it in each token it
# creates (AgentRegistry:ScopeMap, default agents-pull) and cannot change it.
resource "azurerm_container_registry_scope_map" "pull" {
  count = local.count

  name                    = "agents-pull"
  container_registry_name = azurerm_container_registry.agents[0].name
  resource_group_name     = var.resource_group_name
  description             = "Pull-only access to the agent images for installation logins (managed by Terraform)."
  actions = flatten([
    for repository in var.repositories : [
      "repositories/${repository}/content/read",
      "repositories/${repository}/metadata/read",
    ]
  ])
}

# The agent repositories' CI pushes with this one.
resource "azurerm_container_registry_scope_map" "push" {
  count = local.count

  name                    = "agents-push"
  container_registry_name = azurerm_container_registry.agents[0].name
  resource_group_name     = var.resource_group_name
  description             = "Push access to the agent images for CI (managed by Terraform)."
  actions = flatten([
    for repository in var.repositories : [
      "repositories/${repository}/content/read",
      "repositories/${repository}/content/write",
      "repositories/${repository}/metadata/read",
    ]
  ])
}

resource "azurerm_container_registry_token" "push" {
  count = local.count

  name                    = "ci-push"
  container_registry_name = azurerm_container_registry.agents[0].name
  resource_group_name     = var.resource_group_name
  scope_map_id            = azurerm_container_registry_scope_map.push[0].id
}

# Rotate with: tofu apply -replace='module.agent_registry.azurerm_container_registry_token_password.push[0]', then update
# the agent repositories' Actions secret from the vault.
resource "azurerm_container_registry_token_password" "push" {
  count = local.count

  container_registry_token_id = azurerm_container_registry_token.push[0].id

  password1 {}
}

# What the Timing API needs to manage installation logins, and nothing more: it cannot push or pull images, change the
# scope maps or reach any other resource.
resource "azurerm_role_definition" "login_manager" {
  count = local.count

  name        = "VeloTime agent registry login manager (${var.basename})"
  scope       = azurerm_container_registry.agents[0].id
  description = "Creates, reads and deletes tokens on the VeloTime ${var.basename} agent registry and generates their passwords (managed by Terraform)."

  permissions {
    actions = [
      "Microsoft.ContainerRegistry/registries/read",
      "Microsoft.ContainerRegistry/registries/operationStatuses/read",
      "Microsoft.ContainerRegistry/registries/scopeMaps/read",
      "Microsoft.ContainerRegistry/registries/tokens/read",
      "Microsoft.ContainerRegistry/registries/tokens/write",
      "Microsoft.ContainerRegistry/registries/tokens/delete",
      "Microsoft.ContainerRegistry/registries/tokens/operationStatuses/read",
      "Microsoft.ContainerRegistry/registries/generateCredentials/action",
    ]
  }

  assignable_scopes = [azurerm_container_registry.agents[0].id]
}

resource "azurerm_role_assignment" "login_manager" {
  count = var.enabled && var.assign_login_manager ? 1 : 0

  scope                            = azurerm_container_registry.agents[0].id
  role_definition_id               = azurerm_role_definition.login_manager[0].role_definition_resource_id
  principal_id                     = var.login_manager_principal_id
  skip_service_principal_aad_check = true
}

# External Secrets add these to the Timing API's Secret as AgentRegistry__* (clusters/*/applications/velotime-secrets).
resource "azurerm_key_vault_secret" "registry_id" {
  count = local.count

  name         = "velotime-agent-registry-id"
  value        = azurerm_container_registry.agents[0].id
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "login_server" {
  count = local.count

  name         = "velotime-agent-registry-login-server"
  value        = azurerm_container_registry.agents[0].login_server
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "repositories" {
  count = local.count

  name = "velotime-agent-registry-repositories"
  # Key Vault refuses empty values; the Timing API ignores blank entries.
  value        = length(var.images) > 0 ? join(",", var.images) : " "
  key_vault_id = var.key_vault_id
}

# For the agent repositories' Actions secret; the user name is ci-push.
resource "azurerm_key_vault_secret" "push_password" {
  count = local.count

  name         = "velotime-agent-registry-push-password"
  value        = azurerm_container_registry_token_password.push[0].password1[0].value
  key_vault_id = var.key_vault_id
}
