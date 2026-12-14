mock_provider "azuread" {
  mock_resource "azuread_application" {
    defaults = {
      id        = "/applications/00000000-0000-0000-0000-000000000010"
      object_id = "00000000-0000-0000-0000-000000000010"
      client_id = "00000000-0000-0000-0000-000000000011"
    }
  }

  mock_resource "azuread_service_principal" {
    defaults = {
      object_id = "00000000-0000-0000-0000-000000000012"
    }
  }
}

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id       = "00000000-0000-0000-0000-000000000001"
      subscription_id = "00000000-0000-0000-0000-000000000003"
      object_id       = "00000000-0000-0000-0000-000000000004"
    }
  }

  mock_data "azurerm_resource_group" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-rg-test"
    }
  }

  mock_data "azurerm_dns_zone" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-rg-test/providers/Microsoft.Network/dnsZones/example.test"
    }
  }

  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/velotime-test-dns-rotation"
      client_id    = "00000000-0000-0000-0000-000000000005"
      principal_id = "00000000-0000-0000-0000-000000000006"
    }
  }
}

variables {
  basename                      = "test"
  location                      = "swedencentral"
  resource_group_name           = "velotime-infra-test"
  dns_resource_group_name       = "velotime-rg-test"
  dns_zones                     = ["veloti.me", "skati.me"]
  client_secret_vault_secret_id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.KeyVault/vaults/velotime-test/secrets/velotime-dns-azure-client-secret"
}

run "application_owned_by_deployer_and_rotation_identity" {
  command = plan

  assert {
    condition     = azuread_application.dns.display_name == "velotime-test-dns"
    error_message = "The application is named per environment."
  }

  assert {
    condition     = toset(azuread_application.dns.owners) == toset(["00000000-0000-0000-0000-000000000004", "00000000-0000-0000-0000-000000000006"])
    error_message = "Both the deploy identity and the rotation identity must own the application (Application.ReadWrite.OwnedBy)."
  }
}

run "rotation_identity_trusts_only_its_environment" {
  command = plan

  assert {
    condition     = azurerm_federated_identity_credential.github.subject == "repo:asbjorjo@514378/velotime-infra@1368685034:environment:test-dns-rotation" && azurerm_federated_identity_credential.github.issuer == "https://token.actions.githubusercontent.com"
    error_message = "Only the rotation environment's workflow may sign in as the rotation identity."
  }

  assert {
    condition     = azurerm_role_assignment.rotation_secret_officer.scope == var.client_secret_vault_secret_id && azurerm_role_assignment.rotation_secret_officer.principal_id == "00000000-0000-0000-0000-000000000006"
    error_message = "The rotation identity may write only the client secret."
  }
}

run "zone_contributor_on_each_zone_and_reader_on_group" {
  command = plan

  assert {
    condition     = toset(keys(azurerm_role_assignment.zone_contributor)) == toset(["veloti.me", "skati.me"])
    error_message = "Each zone gets DNS Zone Contributor."
  }

  assert {
    condition     = alltrue([for a in azurerm_role_assignment.zone_contributor : a.role_definition_name == "DNS Zone Contributor" && a.principal_id == "00000000-0000-0000-0000-000000000012"])
    error_message = "Zone assignments go to the DNS service principal."
  }

  assert {
    condition     = azurerm_role_assignment.resource_group_reader.role_definition_name == "Reader" && azurerm_role_assignment.resource_group_reader.scope == "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-rg-test"
    error_message = "external-dns needs Reader on the zones' resource group."
  }
}
