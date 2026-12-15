module "network" {
  source = "./network"

  basename         = var.basename
  zone             = var.zone
  gateway_plan     = var.network_gateway_plan
  ip_network_range = var.ip_network_range
}

module "cluster" {
  source = "./cluster"

  basename         = var.basename
  store_kubeconfig = false
  zone             = var.zone
  plan             = var.cluster_plan
  node_groups      = var.cluster_node_groups

  replay_node_plan  = var.cluster_replay_node_plan
  replay_node_group = var.cluster_replay_node_group

  network = module.network.network_id
  gateway = module.network.gateway_id

  ssh_keys        = var.ssh_keys
  admin_ip_filter = var.admin_ip_filter
}

module "cache" {
  source = "./cache"

  basename = var.basename
  network  = module.network.network_id
  zone     = var.zone
  plan     = var.cache_plan

  admin_ip_filter = var.admin_ip_filter
  db_username     = var.cache_db_username

  termination_protection = var.termination_protection
}

module "database" {
  source = "./database"

  basename         = var.basename
  network          = module.network.network_id
  zone             = var.zone
  plan_compute     = var.database_plan_compute
  plan_node_count  = var.database_plan_node_count
  plan_storage_gib = var.database_plan_storage_gib
  plan_backups     = var.database_plan_backups

  maintenance_window_dow  = var.database_maintenance_window_dow
  maintenance_window_time = var.database_maintenance_window_time
  termination_protection  = var.termination_protection

  username = var.database_username

  keycloak_username = var.keycloak_database_username

  velotime_pool_size = var.database_velotime_pool_size
  keycloak_pool_size = var.database_keycloak_pool_size
}

module "servicebus" {
  source = "./servicebus"

  basename            = var.basename
  location            = var.servicebus_location
  resource_group_name = module.keyvault.resource_group_name
  sku                 = var.servicebus_sku
  create_access_rules = var.servicebus_manage_secrets
}

data "azurerm_client_config" "current" {}

# Adopt a namespace created by hand before Terraform managed it (development). A no-op once it is in state.
import {
  for_each = var.servicebus_import_existing ? toset(["existing"]) : toset([])
  to       = module.servicebus.azurerm_servicebus_namespace.instance
  id       = "/subscriptions/${data.azurerm_client_config.current.subscription_id}/resourceGroups/velotime-infra-${var.basename}/providers/Microsoft.ServiceBus/namespaces/velotime-${var.basename}"
}

module "keyvault" {
  source = "./keyvault"

  basename                = var.basename
  location                = var.azure_location
  eso_principal_object_id = var.azure_eso_object_id
  kubernetes_cluster_id   = module.cluster.cluster_id
  termination_protection  = var.termination_protection

  cache_host     = module.cache.database_host
  cache_port     = module.cache.database_port
  cache_username = module.cache.database_username
  cache_password = module.cache.database_password

  database_host           = module.database.database_host
  database_port           = module.database.database_port
  database_pool_port      = module.database.velotime_pool_port
  database_pool_name      = module.database.velotime_pool_name
  database_admin_database = module.database.database_admin_database
  database_admin_username = module.database.database_admin_username
  database_admin_password = module.database.database_admin_password
  database_username       = module.database.database_username
  database_password       = module.database.database_password

  keycloak_database_host      = module.database.database_host
  keycloak_database_port      = module.database.database_port
  keycloak_database_pool_port = module.database.keycloak_pool_port
  keycloak_database_pool_name = module.database.keycloak_pool_name
  keycloak_database_name      = module.database.keycloak_database_name
  keycloak_database_username  = module.database.keycloak_database_username
  keycloak_database_password  = module.database.keycloak_database_password

  keycloak_database_admin_database = module.database.database_admin_database
  keycloak_database_admin_username = module.database.database_admin_username
  keycloak_database_admin_password = module.database.database_admin_password

  write_messagebus_secrets                = var.servicebus_manage_secrets
  messagebus_connection_string            = module.servicebus.runtime_connection_string
  messagebus_management_connection_string = module.servicebus.management_connection_string

  agent_token_send_connection_string   = module.servicebus.agent_token_send_connection_string
  agent_token_listen_connection_string = module.servicebus.agent_token_listen_connection_string

  dns_tenant_id           = module.dns_identity.tenant_id
  dns_subscription_id     = module.dns_identity.subscription_id
  dns_resource_group_name = module.dns_identity.resource_group_name
  dns_client_id           = module.dns_identity.client_id

  write_gateway_ipv4 = var.gateway_floating_ip
  gateway_ipv4       = var.gateway_floating_ip ? upcloud_floating_ip_address.gateway[0].ip_address : ""
}

# The service principal external-dns and cert-manager's DNS-01 solver use for the public DNS zones. Its client
# secret is rotated by the DNS Secret Rotation workflow, outside this approval-gated deployment. It stays off the
# Keycloak-brokered identities below so the infrastructure layer does not depend on Keycloak.
module "dns_identity" {
  source = "./dns-identity"

  basename                      = var.basename
  location                      = var.azure_location
  resource_group_name           = module.keyvault.resource_group_name
  dns_resource_group_name       = var.dns_resource_group_name
  dns_zones                     = toset([var.velotime_dns_zone, var.skating_dns_zone])
  client_secret_vault_secret_id = module.keyvault.dns_client_secret_id
}

# Keycloak-brokered managed identities for pods (VeloTimer docs/azure-workload-identity-plan.md). None unless the
# environment sets azure_federated_identities.
module "identity" {
  source = "./identity"

  basename                = var.basename
  location                = var.azure_location
  resource_group_name     = module.keyvault.resource_group_name
  key_vault_id            = module.keyvault.vault_id
  servicebus_namespace_id = module.servicebus.namespace_id
  issuer                  = var.azure_federation_issuer
  identities              = var.azure_federated_identities
}

# The agent image registry (VeloTimer docs/agent-registry-access-plan.md), one for all environments: production owns
# it, development finds it by name. Installation logins are issued by the Timing API's managed identity (timing-api in
# azure_federated_identities). Off unless the environment sets agent_registry_enabled.
module "agent_registry" {
  source = "./agent-registry"

  enabled                    = var.agent_registry_enabled
  owner                      = var.agent_registry_owner
  token_prefix               = var.agent_registry_token_prefix
  basename                   = var.basename
  location                   = var.azure_location
  resource_group_name        = module.keyvault.resource_group_name
  key_vault_id               = module.keyvault.vault_id
  images                     = var.agent_registry_images
  push_repositories          = var.agent_registry_push_repositories
  assign_login_manager       = contains(keys(var.azure_federated_identities), "timing-api")
  login_manager_principal_id = lookup(module.identity.principal_ids, "timing-api", null)
}

# Transactional email from our own domain through Scaleway TEM (password resets and verification from Keycloak first).
# Off unless the environment sets email_domain.
module "email" {
  source = "./email"

  basename                = var.basename
  domain                  = var.email_domain
  dns_zone                = var.velotime_dns_zone
  dns_resource_group_name = var.dns_resource_group_name
  key_vault_id            = module.keyvault.vault_id
}

# The production gateway load balancer's public IPv4. UpCloud picks the address; the apex records below and the
# gateway's ip_addresses annotation (clusters/production/infrastructure/gateway/patch-upcloud-annotations.yaml, through
# the velotime-gateway-ipv4 vault secret) follow it. release_policy "keep" leaves the address in the account if the
# load balancer is deleted, so a recreated load balancer gets it back. Terraform owns the address and its release
# policy; the UpCloud CCM attaches it. prevent_destroy guards it, because destroying the resource releases the address:
# moving to another zone replaces it, so remove prevent_destroy for that apply and every consumer follows the new
# address. Off (development) creates nothing.
resource "upcloud_floating_ip_address" "gateway" {
  count = var.gateway_floating_ip ? 1 : 0

  zone           = var.zone
  release_policy = "keep"

  lifecycle {
    prevent_destroy = true
  }
}

# The skating host's apex record (VeloTimer docs/multi-sport-plan.md). A zone apex cannot be a CNAME and external-dns
# reads target overrides only from the Gateway, so production external-dns leaves skati.me out and this A record points
# it at the gateway's floating IP. The zone was created by hand; Terraform only manages this record.
resource "azurerm_dns_a_record" "skating_apex" {
  count = var.gateway_floating_ip ? 1 : 0

  name                = "@"
  zone_name           = var.skating_dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 300
  records             = [upcloud_floating_ip_address.gateway[0].ip_address]
}

# The v1 cut-over host's apex record, handled like skati.me's: a zone apex cannot be a CNAME, so production
# external-dns excludes the bare veloti.me name (its subdomains stay managed there) and this A record points it at
# the gateway's floating IP. The zone and the record were created by hand for VeloTimer v1 and imported on 2026-12-10.
resource "azurerm_dns_a_record" "velotime_apex" {
  count = var.gateway_floating_ip ? 1 : 0

  name                = "@"
  zone_name           = var.velotime_dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 300
  records             = [upcloud_floating_ip_address.gateway[0].ip_address]
}
