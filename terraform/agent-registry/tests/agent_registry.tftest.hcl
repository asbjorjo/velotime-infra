mock_provider "azurerm" {
  mock_data "azurerm_resources" {
    defaults = {
      resources = [{
        id                  = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-production/providers/Microsoft.ContainerRegistry/registries/velotimeagents"
        name                = "velotimeagents"
        resource_group_name = "velotime-infra-production"
        type                = "Microsoft.ContainerRegistry/registries"
        location            = "swedencentral"
        tags                = {}
      }]
    }
  }

  mock_resource "azurerm_container_registry" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ContainerRegistry/registries/velotimetestagents"
      login_server = "velotimetestagents.azurecr.io"
    }
  }

  mock_resource "azurerm_container_registry_scope_map" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ContainerRegistry/registries/velotimetestagents/scopeMaps/agents-pull"
    }
  }

  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/velotime-agents-push"
      principal_id = "00000000-0000-0000-0000-000000000010"
      client_id    = "00000000-0000-0000-0000-000000000011"
    }
  }

  mock_resource "azurerm_storage_account" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.Storage/storageAccounts/velotimetestagents"
    }
  }

  mock_resource "azurerm_storage_container" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.Storage/storageAccounts/velotimetestagents/blobServices/default/containers/velotime-agent"
    }
  }

  mock_resource "azurerm_role_definition" {
    defaults = {
      role_definition_resource_id = "/subscriptions/00000000-0000-0000-0000-000000000003/providers/Microsoft.Authorization/roleDefinitions/00000000-0000-0000-0000-000000000009"
    }
  }
}

variables {
  basename            = "test"
  location            = "swedencentral"
  resource_group_name = "velotime-infra-test"
  key_vault_id        = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.KeyVault/vaults/velotime-test"
}

run "disabled_creates_nothing" {
  command = plan

  assert {
    condition     = length(azurerm_container_registry.agents) == 0 && length(azurerm_role_definition.login_manager) == 0 && length(azurerm_key_vault_secret.registry_id) == 0
    error_message = "A disabled registry must create nothing."
  }
}

run "registry_is_private_with_pull_only_installation_map" {
  command = plan

  variables {
    enabled                    = true
    owner                      = true
    registry_name              = "velotimetestagents"
    assign_login_manager       = true
    login_manager_principal_id = "00000000-0000-0000-0000-000000000006"
    images                     = ["agents/velotime-agent-x2", "agents/velotime-agent-p3"]
  }

  assert {
    condition     = azurerm_container_registry.agents[0].name == "velotimetestagents" && azurerm_container_registry.agents[0].sku == "Basic"
    error_message = "The owner creates the named registry on the Basic tier."
  }

  assert {
    condition     = !azurerm_container_registry.agents[0].admin_enabled && !azurerm_container_registry.agents[0].anonymous_pull_enabled
    error_message = "No admin user and no anonymous pulls."
  }

  assert {
    condition     = azurerm_container_registry_scope_map.pull[0].name == "agents-pull" && toset(azurerm_container_registry_scope_map.pull[0].actions) == toset(["repositories/agents/*/content/read", "repositories/agents/*/metadata/read"])
    error_message = "Installation logins may only pull and list the agent repositories (the Timing API's AgentRegistry:ScopeMap default is agents-pull)."
  }

  assert {
    condition     = !contains(azurerm_container_registry_scope_map.pull[0].actions, "repositories/agents/*/content/write")
    error_message = "The pull map must not allow pushes."
  }

  assert {
    condition     = azurerm_key_vault_secret.repositories[0].value == "agents/velotime-agent-x2,agents/velotime-agent-p3"
    error_message = "The image list reaches the Timing API comma-separated."
  }

  assert {
    condition     = azurerm_role_assignment.login_manager[0].principal_id == "00000000-0000-0000-0000-000000000006"
    error_message = "The Timing API identity gets the login manager role."
  }
}

run "login_manager_role_cannot_touch_images_or_scope_maps" {
  command = plan

  variables {
    enabled = true
    owner   = true
  }

  assert {
    condition = alltrue([
      for action in one(azurerm_role_definition.login_manager[0].permissions).actions :
      !strcontains(action, "push") && !strcontains(action, "pull") && !strcontains(action, "scopeMaps/write") && !strcontains(action, "scopeMaps/delete")
      && !strcontains(action, "listCredentials") && !endswith(action, "registries/write") && !endswith(action, "registries/delete")
    ])
    error_message = "The login manager may only manage tokens and generate their passwords."
  }

  assert {
    condition     = length(azurerm_role_assignment.login_manager) == 0
    error_message = "Without the Timing API identity nobody is assigned."
  }
}

run "rejects_bad_repository_patterns" {
  command = plan

  variables {
    enabled      = true
    owner        = true
    repositories = ["Agents/*", "*"]
  }

  expect_failures = [var.repositories]
}

run "other_environments_use_the_shared_registry_with_their_own_prefix" {
  command = plan

  variables {
    enabled                    = true
    token_prefix               = "agent-dev-"
    push_repositories          = { "VeloTime.X2" = { github_repository_id = 1001, repository = "agents/velotime-agent-x2" } }
    assign_login_manager       = true
    login_manager_principal_id = "00000000-0000-0000-0000-000000000007"
  }

  assert {
    condition = (length(azurerm_container_registry.agents) == 0 && length(azurerm_container_registry_scope_map.pull) == 0
    && length(azurerm_user_assigned_identity.push) == 0 && length(azurerm_role_assignment.push) == 0)
    error_message = "Only the owning environment creates the registry, its scope map and the CI push identities."
  }

  assert {
    condition     = azurerm_key_vault_secret.registry_id[0].value == "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-production/providers/Microsoft.ContainerRegistry/registries/velotimeagents"
    error_message = "The Timing API gets the shared registry's ID."
  }

  assert {
    condition     = azurerm_role_assignment.login_manager[0].scope == azurerm_key_vault_secret.registry_id[0].value && azurerm_key_vault_secret.token_prefix[0].value == "agent-dev-"
    error_message = "The environment's Timing API manages logins on the shared registry under its own prefix."
  }

  assert {
    condition     = azurerm_key_vault_secret.login_server[0].value == "velotimeagents.azurecr.io"
    error_message = "The login server follows from the registry name."
  }
}

run "other_environments_wait_for_the_registry_without_failing" {
  command = plan

  override_data {
    target = data.azurerm_resources.shared
    values = {
      resources = []
    }
  }

  variables {
    enabled                    = true
    token_prefix               = "agent-dev-"
    push_repositories          = { "VeloTime.X2" = { github_repository_id = 1001, repository = "agents/velotime-agent-x2" } }
    assign_login_manager       = true
    login_manager_principal_id = "00000000-0000-0000-0000-000000000007"
  }

  assert {
    condition     = length(azurerm_role_definition.login_manager) == 0 && length(azurerm_role_assignment.login_manager) == 0
    error_message = "No role until production has created the registry."
  }

  assert {
    condition     = azurerm_key_vault_secret.registry_id[0].value == " " && azurerm_key_vault_secret.login_server[0].value == " "
    error_message = "The vault gets blanks, so the Timing API's Secret still syncs and reports no registry."
  }
}

run "rejects_prefixes_that_overflow_token_names" {
  command = plan

  variables {
    enabled      = true
    token_prefix = "a-very-long-environment-prefix-"
  }

  expect_failures = [var.token_prefix]
}

run "ci_push_identities_push_only_their_own_image_through_github_oidc" {
  command = plan

  variables {
    enabled       = true
    owner         = true
    registry_name = "velotimetestagents"
    push_repositories = {
      "VeloTime.X2" = { github_repository_id = 1001, repository = "agents/velotime-agent-x2" }
      "VeloTime.P3" = { github_repository_id = 1002, repository = "agents/velotime-agent-p3" }
    }
  }

  assert {
    condition     = azurerm_container_registry.agents[0].role_assignment_mode == "AbacRepositoryPermissions"
    error_message = "Repository conditions need the ABAC role assignment mode."
  }

  assert {
    condition     = azurerm_user_assigned_identity.push["VeloTime.X2"].name == "velotime-agents-push-velotime-x2"
    error_message = "One identity per agent repository, named after it."
  }

  assert {
    condition     = azurerm_federated_identity_credential.push["VeloTime.P3"].subject == "repo:asbjorjo@514378/VeloTime.P3@1002:environment:agent-images"
    error_message = "Each identity trusts only its repository's agent-images environment, by GitHub's immutable subject."
  }

  assert {
    condition = alltrue([for name, assignment in azurerm_role_assignment.push :
      assignment.role_definition_name == "Container Registry Repository Writer"
      && strcontains(assignment.condition, "StringEqualsIgnoreCase '${name == "VeloTime.X2" ? "agents/velotime-agent-x2" : "agents/velotime-agent-p3"}'")
    && length(regexall("ActionMatches", assignment.condition)) == 4])
    error_message = "Each identity may read and write only its own image repository, with every data action of the role conditioned."
  }

  assert {
    condition     = length(azurerm_role_assignment.push) == 2 && length(azurerm_federated_identity_credential.push) == 2
    error_message = "Both agent repositories get a credential and a role."
  }
}

run "deploy_examples_are_public_read_and_each_ci_identity_writes_only_its_own" {
  command = plan

  variables {
    enabled               = true
    owner                 = true
    examples_account_name = "velotimetestagents"
    push_repositories = {
      "VeloTime.X2" = { github_repository_id = 1001, repository = "agents/velotime-agent-x2" }
      "VeloTime.P3" = { github_repository_id = 1002, repository = "agents/velotime-agent-p3" }
    }
  }

  assert {
    condition = (azurerm_storage_account.examples[0].name == "velotimetestagents" && azurerm_storage_account.examples[0].allow_nested_items_to_be_public
    && azurerm_storage_account.examples[0].min_tls_version == "TLS1_2" && azurerm_storage_account.examples[0].https_traffic_only_enabled)
    error_message = "One HTTPS-only account whose containers may be public."
  }

  assert {
    condition     = azurerm_storage_container.examples["VeloTime.X2"].name == "velotime-agent-x2" && azurerm_storage_container.examples["VeloTime.P3"].name == "velotime-agent-p3"
    error_message = "Each agent gets a container named after its image."
  }

  assert {
    condition     = alltrue([for container in azurerm_storage_container.examples : container.container_access_type == "blob"])
    error_message = "Anonymous reads of blobs only; nobody can list the containers."
  }

  assert {
    condition = alltrue([for name, assignment in azurerm_role_assignment.examples :
      assignment.role_definition_name == "Storage Blob Data Contributor"
    && assignment.principal_id == azurerm_user_assigned_identity.push[name].principal_id])
    error_message = "Each CI identity writes its own container (the scope is its container's ID)."
  }
}

run "no_examples_account_without_push_repositories" {
  command = plan

  variables {
    enabled = true
    owner   = true
  }

  assert {
    condition     = length(azurerm_storage_account.examples) == 0
    error_message = "Without agent repositories there is nothing to publish."
  }
}

run "rejects_bad_examples_account_names" {
  command = plan

  variables {
    enabled               = true
    owner                 = true
    examples_account_name = "VeloTime-Agents"
  }

  expect_failures = [var.examples_account_name]
}
