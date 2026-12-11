basename                  = "development"
zone                      = "fi-hel1"
network_gateway_plan      = "essentials"
ip_network_range          = "172.16.3.0/24"
cluster_plan              = "dev-md"
cache_plan                = "1x1xCPU-1GB"
database_plan_compute     = "rdb.development.1CPU-1GB"
database_plan_node_count  = 1
database_plan_storage_gib = 10
database_plan_backups     = "mini"
azure_location            = "swedencentral"
servicebus_location       = "norwayeast"
# The namespace and its two vault secrets were created by hand: import the namespace, keep the secrets.
servicebus_import_existing = true
servicebus_manage_secrets  = false
# PgBouncer pools: rdb.development.1CPU-1GB: max_connections 25 (assumed, as the 2 GB tier), minus 3 reserved, minus 5 for Keycloak.
database_velotime_pool_size = 17
cluster_node_groups = {
  default = { plan = "CLOUDNATIVE-1xCPU-4GB", count = 2 }
}
