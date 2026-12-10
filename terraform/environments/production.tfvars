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
skating_apex_ipv4 = ["145.225.93.61"]
# veloti.me apex A record: VeloTimer v1's current address, so adopting the record changes no traffic. The v1
# cut-over points it at the gateway load balancer.
velotime_apex_ipv4 = ["51.120.98.195"]
