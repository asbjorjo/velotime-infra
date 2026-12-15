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

# The skating host's apex record (VeloTimer docs/multi-sport-plan.md). A zone apex cannot be a CNAME and external-dns
# reads target overrides only from the Gateway, so production external-dns leaves skati.me out and this A record points
# it at the gateway load balancer's IP. The zone was created by hand; Terraform only manages this record. Unset
# (development) creates nothing.
resource "azurerm_dns_a_record" "skating_apex" {
  count = length(var.skating_apex_ipv4) > 0 ? 1 : 0

  name                = "@"
  zone_name           = var.skating_dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 300
  records             = var.skating_apex_ipv4
}

# The production gateway load balancer's public IPv4, which the apex records above and below point at. The UpCloud CCM
# created it with the load balancer (release_policy "release"); the import adopts it and Terraform sets "keep", so the
# address stays in the account if the load balancer is deleted, and the gateway's ip_addresses annotation
# (clusters/production/infrastructure/gateway/patch-upcloud-annotations.yaml) attaches it to a recreated one.
# Terraform only owns the release policy: the CCM attaches the address. prevent_destroy guards the address, because
# destroying the resource would release it. Unset (development) creates and imports nothing.
resource "upcloud_floating_ip_address" "gateway" {
  count = var.gateway_ipv4 != "" ? 1 : 0

  release_policy = "keep"

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = var.gateway_ipv4 != "" ? toset(["existing"]) : toset([])
  to       = upcloud_floating_ip_address.gateway[0]
  id       = var.gateway_ipv4
}

# The v1 cut-over host's apex record, handled like skati.me's: a zone apex cannot be a CNAME, so production
# external-dns excludes the bare veloti.me name (its subdomains stay managed there) and this A record points it at
# the gateway load balancer's IP. The zone and the record were created by hand for VeloTimer v1; the import adopts the
# existing record instead of failing on it, and is a no-op once the record is in state. Unset (development) creates
# and imports nothing.
resource "azurerm_dns_a_record" "velotime_apex" {
  count = length(var.velotime_apex_ipv4) > 0 ? 1 : 0

  name                = "@"
  zone_name           = var.velotime_dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 300
  records             = var.velotime_apex_ipv4
}

import {
  for_each = length(var.velotime_apex_ipv4) > 0 ? toset(["existing"]) : toset([])
  to       = azurerm_dns_a_record.velotime_apex[0]
  id       = "/subscriptions/${data.azurerm_client_config.current.subscription_id}/resourceGroups/${var.dns_resource_group_name}/providers/Microsoft.Network/dnsZones/${var.velotime_dns_zone}/A/@"
}
