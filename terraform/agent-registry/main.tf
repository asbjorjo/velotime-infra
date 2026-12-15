# The agent image registry (VeloTimer docs/agent-registry-access-plan.md). Operators who run a timing agent pull its
# image with their installation's own pull-only login, which admins issue and revoke on the installation's Agent access
# tab. The Timing API creates those logins (registry tokens on the agents-pull scope map) with its Keycloak-brokered
# managed identity, which gets a custom role on this registry only. The registry holds agent images and nothing the
# cluster runs.
#
# There is one registry for all environments (development runs the alpha tags, production latest). The owning
# environment (owner = true, production) creates it with its scope map and the CI push identities; the others look it up by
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

  # GitHub repository name => its slug for Azure names and the image repository it pushes.
  push_repositories = var.enabled && var.owner ? {
    for name, repository in var.push_repositories : name => {
      github_repository_id = repository.github_repository_id
      repository           = repository.repository
      slug                 = replace(lower(name), "/[^a-z0-9-]/", "-")
    }
  } : {}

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
  # Entra role assignments can carry repository conditions (ABAC), so each agent repository's CI identity can push
  # only its own image. Installation logins (tokens on scope maps) and the Timing API's control-plane role are not
  # affected; AcrPull/AcrPush assignments would no longer be honored.
  role_assignment_mode = "AbacRepositoryPermissions"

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

# CI pushes: one managed identity per agent repository, signed in from that repository's GitHub Actions environment
# (push_environment) through OIDC, so no password is stored anywhere. Each may push only its own image repository.
resource "azurerm_user_assigned_identity" "push" {
  for_each = local.push_repositories

  name                = "velotime-agents-push-${each.value.slug}"
  location            = var.location
  resource_group_name = var.resource_group_name

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }
}

resource "azurerm_federated_identity_credential" "push" {
  for_each = local.push_repositories

  name                      = "github-${each.value.slug}-${var.push_environment}"
  user_assigned_identity_id = azurerm_user_assigned_identity.push[each.key].id
  issuer                    = "https://token.actions.githubusercontent.com"
  # GitHub's immutable subject: owner and repository carry their numeric IDs, so a renamed, transferred or recreated
  # repository with the same name cannot match.
  subject  = "repo:${var.github_owner}@${var.github_owner_id}/${each.key}@${each.value.github_repository_id}:environment:${var.push_environment}"
  audience = ["api://AzureADTokenExchange"]
}

# Push and pull of the one repository; the condition covers every data action of the role.
resource "azurerm_role_assignment" "push" {
  for_each = local.push_repositories

  scope                            = azurerm_container_registry.agents[0].id
  role_definition_name             = "Container Registry Repository Writer"
  principal_id                     = azurerm_user_assigned_identity.push[each.key].principal_id
  principal_type                   = "ServicePrincipal"
  skip_service_principal_aad_check = true
  description                      = "CI of ${var.github_owner}/${each.key} pushes ${each.value.repository}."
  condition_version                = "2.0"
  condition                        = <<-EOT
    (
     (
      !(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/content/read'})
      AND
      !(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/metadata/read'})
      AND
      !(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/content/write'})
      AND
      !(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/metadata/write'})
     )
     OR
     (
      @Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase '${each.value.repository}'
     )
    )
  EOT
}

# Deploy examples (each agent repository's deploy/ folder: Compose file, .env.example, collector config, README) for
# operators to download without a login, while the agent repositories and images stay private. The examples hold no
# secrets. One public-read container per agent (anonymous blob reads, no listing), named after its image repository's
# last segment; each CI push identity may write only its own container. Shared keys stay enabled because the provider
# provisions containers with them; nothing else uses them.
resource "azurerm_storage_account" "examples" {
  count = length(local.push_repositories) > 0 ? 1 : 0

  name                            = var.examples_account_name
  location                        = var.location
  resource_group_name             = var.resource_group_name
  account_kind                    = "StorageV2"
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = true
  default_to_oauth_authentication = true

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }
}

resource "azurerm_storage_container" "examples" {
  for_each = local.push_repositories

  name                  = element(split("/", each.value.repository), -1)
  storage_account_id    = azurerm_storage_account.examples[0].id
  container_access_type = "blob"
}

resource "azurerm_role_assignment" "examples" {
  for_each = local.push_repositories

  scope                            = azurerm_storage_container.examples[each.key].id
  role_definition_name             = "Storage Blob Data Contributor"
  principal_id                     = azurerm_user_assigned_identity.push[each.key].principal_id
  principal_type                   = "ServicePrincipal"
  skip_service_principal_aad_check = true
  description                      = "CI of ${var.github_owner}/${each.key} publishes its deploy examples."
}
