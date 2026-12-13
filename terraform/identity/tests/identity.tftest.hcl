mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
    }
  }

  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ManagedIdentity/userAssignedIdentities/velotime-test-statistics-processor"
      client_id    = "00000000-0000-0000-0000-000000000005"
      principal_id = "00000000-0000-0000-0000-000000000006"
    }
  }
}

variables {
  basename                = "test"
  location                = "swedencentral"
  resource_group_name     = "velotime-infra-test"
  key_vault_id            = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.KeyVault/vaults/velotime-test"
  servicebus_namespace_id = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.ServiceBus/namespaces/velotime-test"
  issuer                  = "https://auth.example.test/realms/velotime"
}

run "no_identities_create_nothing" {
  command = plan

  variables {
    identities = {}
  }

  assert {
    condition     = length(azurerm_user_assigned_identity.instance) == 0 && length(azurerm_key_vault_secret.tenant_id) == 0
    error_message = "Environments without identities must not create any."
  }
}

run "identity_trusts_keycloak_subject_with_scoped_roles" {
  variables {
    identities = {
      statistics-processor = {
        subject          = "velotime.azure.statistics-processor"
        servicebus_roles = ["Azure Service Bus Data Receiver", "Azure Service Bus Data Sender"]
      }
    }
  }

  assert {
    condition     = azurerm_federated_identity_credential.keycloak["statistics-processor"].issuer == "https://auth.example.test/realms/velotime"
    error_message = "The federated credential must trust the realm issuer."
  }

  assert {
    condition     = azurerm_federated_identity_credential.keycloak["statistics-processor"].subject == "velotime.azure.statistics-processor"
    error_message = "The subject must be the Keycloak client ID."
  }

  assert {
    condition     = length(azurerm_federated_identity_credential.keycloak["statistics-processor"].audience) == 1 && contains(azurerm_federated_identity_credential.keycloak["statistics-processor"].audience, "api://AzureADTokenExchange")
    error_message = "Entra token exchange needs the api://AzureADTokenExchange audience."
  }

  assert {
    condition     = length(azurerm_role_assignment.servicebus) == 2 && alltrue([for a in values(azurerm_role_assignment.servicebus) : a.scope == var.servicebus_namespace_id])
    error_message = "Each Service Bus role must be assigned on the namespace."
  }

  assert {
    condition     = azurerm_key_vault_secret.client_id["statistics-processor"].name == "velotime-azure-statistics-processor-client-id" && azurerm_key_vault_secret.tenant_id[0].value == "00000000-0000-0000-0000-000000000001"
    error_message = "The client and tenant IDs must reach the vault under the names the ExternalSecret reads."
  }
}

run "rejects_issuer_with_trailing_slash_and_unknown_roles" {
  command = plan

  variables {
    issuer = "https://auth.example.test/realms/velotime/"
    identities = {
      broken = {
        subject          = "x"
        servicebus_roles = ["Contributor"]
      }
    }
  }

  expect_failures = [var.issuer, var.identities]
}
