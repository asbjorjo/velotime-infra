# The agent image registry (VeloTimer docs/agent-registry-access-plan.md). Operators who run a timing agent pull its
# image with their installation's own pull-only login, which admins issue and revoke on the installation's Agent access
# tab. The Timing API creates those logins (registry tokens on the agents-pull scope map) with its Keycloak-brokered
# managed identity, which gets a custom role on this registry only. The registry holds agent images and nothing the
# cluster runs.
#
# There is one registry for all environments (development runs the alpha tags, production latest). The owning
# environment (owner = true, production) creates it with its scope maps and CI push token; the others look it up by
# name and only add their Timing API's role and their vault values. Each environment's logins carry its own
# token_prefix. The environments deploy in parallel, so a lookup that finds no registry yet is not an error: the vault
# then gets blank values (the Timing API reports the registry as not set up) and the next apply after production's
# completes the setup. Nothing is created unless enabled.

locals {
  count       = var.enabled ? 1 : 0
  owner_count = var.enabled && var.owner ? 1 : 0
  user_count  = var.enabled && !var.owner ? 1 : 0

  shared = var.enabled && !var.owner ? one(data.azurerm_resources.shared[0].resources) : null
  # True once the registry exists: always for the owner, after the owner's apply for the others.
  available    = var.enabled && (var.owner || local.shared != null)
  usable_count = local.available ? 1 : 0

  registry_id           = !local.available ? null : (var.owner ? azurerm_container_registry.agents[0].id : local.shared.id)
  registry_login_server = !local.available ? null : (var.owner ? azurerm_container_registry.agents[0].login_server : "${var.registry_name}.azurecr.io")
}

# A list lookup, unlike azurerm_container_registry's data source, finds nothing instead of failing.
data "azurerm_resources" "shared" {
  count = local.user_count

  type                = "Microsoft.ContainerRegistry/registries"
  name                = var.registry_name
  resource_group_name = var.registry_resource_group_name
}

resource "azurerm_container_registry" "agents" {
  count = local.owner_count

  name                   = var.registry_name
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
  count = local.owner_count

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
  count = local.owner_count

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
  count = local.owner_count

  name                    = "ci-push"
  container_registry_name = azurerm_container_registry.agents[0].name
  resource_group_name     = var.resource_group_name
  scope_map_id            = azurerm_container_registry_scope_map.push[0].id
}

# Rotate with: tofu apply -replace='module.agent_registry.azurerm_container_registry_token_password.push[0]', then update
# the agent repositories' Actions secret from the vault.
resource "azurerm_container_registry_token_password" "push" {
  count = local.owner_count

  container_registry_token_id = azurerm_container_registry_token.push[0].id

  password1 {}
}

# What the Timing API needs to manage installation logins, and nothing more: it cannot push or pull images, change the
# scope maps or reach any other resource. Token permissions cannot be limited by name, so each environment's Timing API
# could manage the other's logins; they only ever pull agent images, which is accepted (owner, 2026-12-15).
resource "azurerm_role_definition" "login_manager" {
  count = local.usable_count

  name        = "VeloTime agent registry login manager (${var.basename})"
  scope       = local.registry_id
  description = "Creates, reads and deletes tokens on the VeloTime agent registry and generates their passwords, for the ${var.basename} Timing API (managed by Terraform)."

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

  assignable_scopes = [local.registry_id]
}

resource "azurerm_role_assignment" "login_manager" {
  count = local.available && var.assign_login_manager ? 1 : 0

  scope                            = local.registry_id
  role_definition_id               = azurerm_role_definition.login_manager[0].role_definition_resource_id
  principal_id                     = var.login_manager_principal_id
  skip_service_principal_aad_check = true
}

# External Secrets add these to the Timing API's Secret as AgentRegistry__* (clusters/*/applications/velotime-secrets).
resource "azurerm_key_vault_secret" "registry_id" {
  count = local.count

  name = "velotime-agent-registry-id"
  # Key Vault refuses empty values; the Timing API treats a blank as not configured.
  value        = coalesce(local.registry_id, " ")
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "login_server" {
  count = local.count

  name         = "velotime-agent-registry-login-server"
  value        = coalesce(local.registry_login_server, " ")
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "repositories" {
  count = local.count

  name = "velotime-agent-registry-repositories"
  # Key Vault refuses empty values; the Timing API ignores blank entries.
  value        = length(var.images) > 0 ? join(",", var.images) : " "
  key_vault_id = var.key_vault_id
}

# Logins are named <prefix><installation id>; the prefix tells the environments' logins apart in the shared registry.
resource "azurerm_key_vault_secret" "token_prefix" {
  count = local.count

  name         = "velotime-agent-registry-token-prefix"
  value        = var.token_prefix
  key_vault_id = var.key_vault_id
}

# For the agent repositories' Actions secret; the user name is ci-push.
resource "azurerm_key_vault_secret" "push_password" {
  count = local.owner_count

  name         = "velotime-agent-registry-push-password"
  value        = azurerm_container_registry_token_password.push[0].password1[0].value
  key_vault_id = var.key_vault_id
}
