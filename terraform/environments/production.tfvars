basename                  = "production"
zone                      = "fi-hel1"
network_gateway_plan      = "essentials"
ip_network_range          = "172.16.2.0/24"
cluster_plan              = "dev-md"
cache_plan                = "1x1xCPU-1GB"
database_plan_compute     = "rdb.standard.2CPU-8GB"
database_plan_node_count  = 1
database_plan_storage_gib = 100
database_plan_backups     = "regular"
azure_location            = "swedencentral"
termination_protection    = true
# 00:00 Europe/Oslo on Tuesday in winter (CET, UTC+1); 01:00 in summer (CEST). UpCloud takes the window in UTC.
database_maintenance_window_dow  = "monday"
database_maintenance_window_time = "23:00:00"
servicebus_location              = "norwayeast"
# PgBouncer pools: 100 server connections for velotimedb, 10 for Keycloak (owner, 2026-12-05).
database_velotime_pool_size = 100
database_keycloak_pool_size = 10
# skati.me apex A record: the production gateway load balancer lb-0a5c6fb40e3246e4a47ab07ec71ad248-1.upcloudlb.com.
# The address is pinned in the gateway's ip_addresses and kept by gateway_ipv4 (README "Fixed gateway IP"): keep them equal.
skating_apex_ipv4 = ["145.225.93.61"]
# veloti.me apex A record: the same gateway load balancer since the v1 cut-over (VeloTimer v1 was 51.120.98.195).
velotime_apex_ipv4 = ["145.225.93.61"]
# Gateway load balancer address: adopted with release_policy keep, so a recreated load balancer gets it back.
gateway_ipv4 = "145.225.93.61"
# Replay node group: 0 nodes while idle, up to 2 while Timing/Statistics replay pods run (clusters/production/replay-nodes).
cluster_replay_node_group = true
# Starter 4 vCPU/8 GB (owner, 2026-12-11): one node holds all six replay pods (3 x 512Mi + 3 x 512Mi/250m CPU),
# so the sizer rarely needs a second; ~EUR 0.03 an hour while it exists.
cluster_replay_node_plan = "STARTER-4xCPU-8GB"
# 3 x Starter 2 vCPU/8 GB (owner, 2026-12-11): ~EUR 54 a month instead of ~EUR 69 for the old `default` group of
# 4 x Cloud Native 2 vCPU/4 GB; with one node drained, memory requests fill ~58% of the other two.
cluster_node_groups = {
  main = { plan = "STARTER-2xCPU-8GB", count = 3 }
}

# Transactional email (terraform/email): Scaleway TEM sending from no-reply@mail.veloti.me. Keycloak reads the
# velotime-smtp-* vault secrets (keycloak-realm-email in keycloak-admin-bootstrap).
email_domain = "mail.veloti.me"

# Keycloak-brokered Azure identities (VeloTimer docs/azure-workload-identity-plan.md), as on development: the Service Bus
# hosts reach the namespace without SAS connection strings. Keycloak clients come from keycloak-admin-bootstrap
# (clusters/production/applications/keycloak-admin-bootstrap). The SAS strings stay in the Secrets until these have run.
azure_federation_issuer = "https://auth.veloti.me/realms/velotime"
azure_federated_identities = {
  # Subject is the velotime.azure.statistics-processor client scope on the processor's API client (AZURE_SHARED_CLIENTS).
  statistics-processor = {
    subject          = "velotime.azure.statistics-processor"
    servicebus_roles = ["Azure Service Bus Data Receiver", "Azure Service Bus Data Sender"]
  }
  # Data Owner: its agent subscription reconciler creates and deletes control topic subscriptions.
  timing-processor = {
    subject          = "velotime.azure.timing-processor"
    servicebus_roles = ["Azure Service Bus Data Owner"]
  }
  timing-api = {
    subject          = "velotime.azure.timing-api"
    servicebus_roles = ["Azure Service Bus Data Sender"]
  }
  facilities-api = {
    subject          = "velotime.azure.facilities-api"
    servicebus_roles = ["Azure Service Bus Data Sender"]
  }
  # Data Owner: the topology hook job creates and updates topics, subscriptions and rules.
  messagebus-topology = {
    subject          = "velotime.azure.messagebus-topology"
    servicebus_roles = ["Azure Service Bus Data Owner"]
  }
}
