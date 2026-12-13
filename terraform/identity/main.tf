# Keycloak-brokered Azure identities (VeloTimer docs/azure-workload-identity-plan.md). UKS issues service account
# tokens as https://kubernetes.default.svc.cluster.local, which Entra ID cannot read, so pods trade their token at
# Keycloak (keycloak-admin-bootstrap azure_federation.py) and Entra trusts the Keycloak realm instead. Each identity is
# a user-assigned managed identity whose federated credential accepts tokens with sub = its Keycloak client ID.
data "azurerm_client_config" "current" {}

locals {
  servicebus_roles = merge([
    for key, identity in var.identities : {
      for role in identity.servicebus_roles : "${key}/${role}" => { identity = key, role = role }
    }
  ]...)
}

resource "azurerm_user_assigned_identity" "instance" {
  for_each = var.identities

  name                = "velotime-${var.basename}-${each.key}"
  location            = var.location
  resource_group_name = var.resource_group_name

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }
}

resource "azurerm_federated_identity_credential" "keycloak" {
  for_each = var.identities

  name                      = "keycloak"
  user_assigned_identity_id = azurerm_user_assigned_identity.instance[each.key].id
  issuer                    = var.issuer
  subject                   = each.value.subject
  audience                  = ["api://AzureADTokenExchange"]
}

resource "azurerm_role_assignment" "servicebus" {
  for_each = local.servicebus_roles

  scope                            = var.servicebus_namespace_id
  role_definition_name             = each.value.role
  principal_id                     = azurerm_user_assigned_identity.instance[each.value.identity].principal_id
  skip_service_principal_aad_check = true
}

# The IDs are not secret, but the vault is how they reach the cluster (ExternalSecrets add them to a service's Secret
# as AzureIdentity__ClientId / AzureIdentity__TenantId).
resource "azurerm_key_vault_secret" "client_id" {
  for_each = var.identities

  name         = "velotime-azure-${each.key}-client-id"
  value        = azurerm_user_assigned_identity.instance[each.key].client_id
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "tenant_id" {
  count = length(var.identities) > 0 ? 1 : 0

  name         = "velotime-azure-tenant-id"
  value        = data.azurerm_client_config.current.tenant_id
  key_vault_id = var.key_vault_id
}
