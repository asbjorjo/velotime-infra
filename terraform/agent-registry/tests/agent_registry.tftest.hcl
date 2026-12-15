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
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ContainerRegistry/registries/velotimetestagents/scopeMaps/agents-push"
    }
  }

  mock_resource "azurerm_container_registry_token" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ContainerRegistry/registries/velotimetestagents/tokens/ci-push"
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
    assign_login_manager       = true
    login_manager_principal_id = "00000000-0000-0000-0000-000000000007"
  }

  assert {
    condition = (length(azurerm_container_registry.agents) == 0 && length(azurerm_container_registry_scope_map.pull) == 0
    && length(azurerm_container_registry_token.push) == 0 && length(azurerm_key_vault_secret.push_password) == 0)
    error_message = "Only the owning environment creates the registry, its scope maps and the CI push token."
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
