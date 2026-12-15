# Resolves the Terraform SP's tenant/object id and the RBAC-eligible principal for self-assignment.
data "azurerm_client_config" "current" {}

resource "azurerm_resource_group" "instance" {
  name     = "velotime-infra-${var.basename}"
  location = var.location
}

resource "azurerm_key_vault" "instance" {
  name                       = "velotime-${var.basename}"
  resource_group_name        = azurerm_resource_group.instance.name
  location                   = azurerm_resource_group.instance.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = var.termination_protection
  soft_delete_retention_days = 90
}

resource "azurerm_role_assignment" "terraform_secrets_officer" {
  scope                = azurerm_key_vault.instance.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "eso_secrets_user" {
  scope                            = azurerm_key_vault.instance.id
  role_definition_name             = "Key Vault Secrets User"
  principal_id                     = var.eso_principal_object_id
  skip_service_principal_aad_check = true
}

# RBAC role assignments take time to propagate; wait before writing secrets on first apply.
resource "time_sleep" "rbac_propagation" {
  depends_on = [
    azurerm_role_assignment.terraform_secrets_officer
  ]

  create_duration = "30s"
}

resource "random_password" "keycloak_client" {
  for_each = toset([
    "keycloak-bootstrap-admin-client-secret",
    "keycloak-operator-client-secret",
    "velotime-statistics-secret",
    "velotime-timing-secret",
    "velotime-webui-directory-secret",
  ])

  length  = 32
  special = false
}

resource "azurerm_key_vault_secret" "keycloak_client" {
  for_each = toset(keys(random_password.keycloak_client))

  name         = each.key
  value        = random_password.keycloak_client[each.key].result
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]

  lifecycle {
    ignore_changes = [value]
  }
}

resource "azurerm_key_vault_secret" "cache_host" {
  name         = "velotime-cache-host"
  value        = var.cache_host
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "cache_port" {
  name         = "velotime-cache-port"
  value        = var.cache_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "cache_username" {
  name         = "velotime-cache-username"
  value        = var.cache_username
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "cache_password" {
  name         = "velotime-cache-password"
  value        = var.cache_password
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_host" {
  name         = "velotime-database-host"
  value        = var.database_host
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_port" {
  name         = "velotime-database-port"
  value        = var.database_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_pool_port" {
  name         = "velotime-database-pool-port"
  value        = var.database_pool_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_pool_name" {
  name         = "velotime-database-pool-name"
  value        = var.database_pool_name
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_pool_port" {
  name         = "keycloak-database-pool-port"
  value        = var.keycloak_database_pool_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_pool_name" {
  name         = "keycloak-database-pool-name"
  value        = var.keycloak_database_pool_name
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_admin_port" {
  name         = "velotime-database-admin-port"
  value        = var.database_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_username" {
  name         = "velotime-database-user"
  value        = var.database_username
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_password" {
  name         = "velotime-database-password"
  value        = var.database_password
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_admin_database" {
  name         = "velotime-database-admin-database"
  value        = var.database_admin_database
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_admin_username" {
  name         = "velotime-database-admin-user"
  value        = var.database_admin_username
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "database_admin_password" {
  name         = "velotime-database-admin-password"
  value        = var.database_admin_password
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_host" {
  name         = "keycloak-database-host"
  value        = var.keycloak_database_host
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_port" {
  name         = "keycloak-database-port"
  value        = var.keycloak_database_port
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_name" {
  name         = "keycloak-database-name"
  value        = var.keycloak_database_name
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_username" {
  name         = "keycloak-database-user"
  value        = var.keycloak_database_username
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_password" {
  name         = "keycloak-database-password"
  value        = var.keycloak_database_password
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_admin_database" {
  name         = "keycloak-database-admin-database"
  value        = var.keycloak_database_admin_database
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_admin_username" {
  name         = "keycloak-database-admin-user"
  value        = var.keycloak_database_admin_username
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "keycloak_database_admin_password" {
  name         = "keycloak-database-admin-password"
  value        = var.keycloak_database_admin_password
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "messagebus" {
  count = var.write_messagebus_secrets ? 1 : 0

  name         = "velotime-messagebus"
  value        = var.messagebus_connection_string
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "messagebus_management" {
  count = var.write_messagebus_secrets ? 1 : 0

  name         = "velotime-messagebus-management"
  value        = var.messagebus_management_connection_string
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# The replay node sizer (clusters/production/replay-nodes) reads the cluster UUID from here. Its UpCloud API token,
# upcloud-autoscaler-token (named for the cluster autoscaler it replaced), is set by hand: the provider cannot
# create API tokens.
resource "azurerm_key_vault_secret" "kubernetes_cluster_id" {
  name         = "upcloud-cluster-id"
  value        = var.kubernetes_cluster_id
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# Agent token signing rules for the Timing API (VeloTimer docs/agent-onboarding-plan.md).
resource "azurerm_key_vault_secret" "agent_token_send" {
  name         = "velotime-agent-token-send"
  value        = var.agent_token_send_connection_string
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "agent_token_listen" {
  name         = "velotime-agent-token-listen"
  value        = var.agent_token_listen_connection_string
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# Encrypts secret agent settings at rest in the Timing database (VeloTimer docs/agent-remote-configuration-plan.md):
# 32 random bytes in base64, read by the Timing API as Agents__ConfigurationKey. Generated once and never replaced by
# Terraform; to rotate, move the old value to Agents__PreviousConfigurationKeys__0 first, then set a new one by hand.
resource "random_bytes" "agent_configuration_key" {
  length = 32
}

resource "azurerm_key_vault_secret" "agent_configuration_key" {
  name         = "velotime-agent-configuration-key"
  value        = random_bytes.agent_configuration_key.base64
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# Strava echoes this token when the export push subscription is created (VeloTimer README "Session export").
# The Strava client ID and secret are the sign-in app's keycloak-strava-* secrets, set by hand.
resource "random_password" "strava_webhook_verify_token" {
  length  = 32
  special = false
}

resource "azurerm_key_vault_secret" "strava_webhook_verify_token" {
  name         = "velotime-strava-webhook-verify-token"
  value        = random_password.strava_webhook_verify_token.result
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]

  lifecycle {
    ignore_changes = [value]
  }
}

# The DNS service principal (terraform/dns-identity) for external-dns and cert-manager's DNS-01 solver. The
# ExternalSecrets in external-dns-secrets and cert-manager-dns01-secrets read these.
resource "azurerm_key_vault_secret" "dns_tenant_id" {
  name         = "velotime-dns-azure-tenant-id"
  value        = var.dns_tenant_id
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "dns_subscription_id" {
  name         = "velotime-dns-azure-subscription-id"
  value        = var.dns_subscription_id
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "dns_resource_group" {
  name         = "velotime-dns-azure-resource-group"
  value        = var.dns_resource_group_name
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

resource "azurerm_key_vault_secret" "dns_client_id" {
  name         = "velotime-dns-azure-client-id"
  value        = var.dns_client_id
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# Terraform only creates the secret. The DNS Secret Rotation workflow writes every real value as a new version, so
# Terraform never sees a password; until its first run the secret holds this placeholder.
resource "azurerm_key_vault_secret" "dns_client_secret" {
  name         = "velotime-dns-azure-client-secret"
  value        = "pending-rotation"
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]

  lifecycle {
    ignore_changes = [value, expiration_date, tags]
  }
}

# Encrypts the Export service's Data Protection key ring (VeloTimer README "Session export"), which protects riders'
# Strava tokens in the same database: 32 random bytes in base64, read as Export__KeyRingKey. Generated once; replacing
# it makes the stored tokens unreadable and riders connect Strava again.
resource "random_bytes" "export_key_ring_key" {
  length = 32
}

resource "azurerm_key_vault_secret" "export_key_ring_key" {
  name         = "velotime-export-key-ring-key"
  value        = random_bytes.export_key_ring_key.base64
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}

# The production gateway's floating IPv4 for its ip_addresses annotation: the gateway-vars ExternalSecret renders it
# into flux-system/gateway-vars, which the gateway Kustomization substitutes (postBuild.substituteFrom).
resource "azurerm_key_vault_secret" "gateway_ipv4" {
  count = var.write_gateway_ipv4 ? 1 : 0

  name         = "velotime-gateway-ipv4"
  value        = var.gateway_ipv4
  key_vault_id = azurerm_key_vault.instance.id
  depends_on   = [time_sleep.rbac_propagation]
}
