basename                  = "development"
zone                      = "fi-hel1"
network_gateway_plan      = "essentials"
ip_network_range          = "172.16.3.0/24"
cluster_plan              = "dev-md"
cluster_node_plan         = "CLOUDNATIVE-1xCPU-4GB"
cluster_node_count        = 2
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
