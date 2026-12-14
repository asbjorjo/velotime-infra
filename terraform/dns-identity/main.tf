# The DNS service principal for external-dns and cert-manager's DNS-01 solver. It stays a client-secret identity on
# purpose: the infrastructure layer must not depend on Keycloak (the brokered identities in ../identity do), and
# neither tool's Azure DNS integration accepts a client certificate (external-dns: client secret, workload or managed
# identity; cert-manager: client secret or managed identity).
#
# Terraform owns the application, its roles and the rotation identity; it never holds a password. The DNS Secret
# Rotation workflow (.github/workflows/dns-secret-rotation.yml) signs in as the rotation identity from its own GitHub
# environment, <basename>-dns-rotation, which needs no approval: that identity can only manage the passwords of
# applications it owns (this one) and write the one vault secret. It adds a new password before the newest is
# rotation-days old, writes it to the vault, and removes passwords only once they have expired, so the cluster keeps a
# valid one until External Secrets syncs the next.
data "azurerm_client_config" "current" {}

data "azurerm_resource_group" "dns" {
  name = var.dns_resource_group_name
}

data "azurerm_dns_zone" "zone" {
  for_each = var.dns_zones

  name                = each.key
  resource_group_name = var.dns_resource_group_name
}

resource "azurerm_user_assigned_identity" "rotation" {
  name                = "velotime-${var.basename}-dns-rotation"
  location            = var.location
  resource_group_name = var.resource_group_name

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }
}

resource "azurerm_federated_identity_credential" "github" {
  name                      = "github-${var.basename}-dns-rotation"
  user_assigned_identity_id = azurerm_user_assigned_identity.rotation.id
  issuer                    = "https://token.actions.githubusercontent.com"
  # GitHub's immutable subject: owner and repository carry their numeric IDs, so a renamed, transferred or recreated
  # repository with the same name cannot match.
  subject  = "repo:${var.github_owner}@${var.github_owner_id}/${var.github_repository}@${var.github_repository_id}:environment:${var.basename}-dns-rotation"
  audience = ["api://AzureADTokenExchange"]
}

# Owners: the deploy identity (Application.ReadWrite.OwnedBy lets it manage only applications it owns) and the
# rotation identity (same permission, granted by hand once; see README "DNS service principal").
resource "azuread_application" "dns" {
  display_name = "velotime-${var.basename}-dns"
  owners       = [data.azurerm_client_config.current.object_id, azurerm_user_assigned_identity.rotation.principal_id]
  notes        = "external-dns and cert-manager DNS-01 for ${var.basename}. Managed by velotime-infra terraform/dns-identity; the DNS Secret Rotation workflow rotates its client secret."

  # Passwords belong to the rotation workflow.
  lifecycle {
    ignore_changes = [password]
  }
}

resource "azuread_service_principal" "dns" {
  client_id = azuread_application.dns.client_id
  owners    = [data.azurerm_client_config.current.object_id]
}

resource "azurerm_role_assignment" "resource_group_reader" {
  scope                = data.azurerm_resource_group.dns.id
  role_definition_name = "Reader"
  principal_id         = azuread_service_principal.dns.object_id

  # A new service principal takes a while to replicate; the assignment would otherwise fail its lookup.
  skip_service_principal_aad_check = true
}

resource "azurerm_role_assignment" "zone_contributor" {
  for_each = var.dns_zones

  scope                            = data.azurerm_dns_zone.zone[each.key].id
  role_definition_name             = "DNS Zone Contributor"
  principal_id                     = azuread_service_principal.dns.object_id
  skip_service_principal_aad_check = true
}

# Scoped to the one secret: the rotation identity cannot read or write anything else in the vault.
resource "azurerm_role_assignment" "rotation_secret_officer" {
  scope                            = var.client_secret_vault_secret_id
  role_definition_name             = "Key Vault Secrets Officer"
  principal_id                     = azurerm_user_assigned_identity.rotation.principal_id
  skip_service_principal_aad_check = true
}
