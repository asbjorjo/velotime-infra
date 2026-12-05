basename                  = "production"
zone                      = "fi-hel1"
network_gateway_plan      = "essentials"
ip_network_range          = "172.16.2.0/24"
cluster_plan              = "dev-md"
cluster_node_plan         = "CLOUDNATIVE-2xCPU-4GB"
cluster_node_count        = 4
cache_plan                = "1x1xCPU-1GB"
database_plan_compute     = "rdb.standard.2CPU-8GB"
database_plan_node_count  = 1
database_plan_storage_gib = 50
database_plan_backups     = "regular"
azure_location            = "swedencentral"
termination_protection    = true
# 00:00 Europe/Oslo on Tuesday in winter (CET, UTC+1); 01:00 in summer (CEST). UpCloud takes the window in UTC.
database_maintenance_window_dow  = "monday"
database_maintenance_window_time = "23:00:00"
servicebus_location              = "norwayeast"
# PgBouncer pools: rdb.standard.2CPU-8GB: max_connections 200, minus 3 reserved, minus 5 for Keycloak.
database_velotime_pool_size = 192
