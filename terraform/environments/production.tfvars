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
# Gateway load balancer floating IPv4 (README "Fixed gateway IP"): UpCloud picks it, release_policy keep, and the
# skati.me and veloti.me apex A records point at it. Adopted 2026-12-15 (145.225.93.61, VeloTimer v1 was 51.120.98.195).
gateway_floating_ip = true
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
    servicebus_roles = ["Azure Service Bus Data Sender", "Azure Service Bus Data Receiver"]
  }
  # Device data changes: sends RidingSessionChangedV1 to velotime-statistics through the Statistics outbox.
  statistics-api = {
    subject          = "velotime.azure.statistics-api"
    servicebus_roles = ["Azure Service Bus Data Sender"]
  }
  # Auto-export: receives RidingSessionChangedV1 from velotime-statistics (subscription export).
  export-api = {
    subject          = "velotime.azure.export-api"
    servicebus_roles = ["Azure Service Bus Data Receiver"]
  }
  # Track sensors: receives FacilityAtmosphericReadingV1 from velotime-timing (subscription conditions).
  conditions-api = {
    subject          = "velotime.azure.conditions-api"
    servicebus_roles = ["Azure Service Bus Data Receiver"]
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

# Agent image registry (VeloTimer docs/agent-registry-access-plan.md): operators pull agent images with a pull-only
# login per installation, issued on its Agent access tab. Production owns the one registry; development picks it up
# on its first apply after production's. List the agent repositories (under agents/) in agent_registry_images, with the tag to run (alpha on
# development, latest on production), so admins see what each login can pull. Atmos has no stable release yet: move it to latest then.
agent_registry_enabled      = true
agent_registry_owner        = true
agent_registry_token_prefix = "agent-"
agent_registry_images       = ["agents/velotime-agent-x2:latest", "agents/velotime-agent-p3:latest", "agents/velotime-agent-atmos:alpha"]
# CI pushes through GitHub OIDC from each repository's agent-images environment, one image repository each. GitHub's
# immutable OIDC subject carries the numeric repository IDs (gh api repos/asbjorjo/<name> --jq .id). The client IDs
# come out as the agent_registry_push_client_ids output.
agent_registry_push_repositories = {
  "VeloTime.X2"    = { github_repository_id = 450054108, repository = "agents/velotime-agent-x2" }
  "VeloTime.P3"    = { github_repository_id = 1441168768, repository = "agents/velotime-agent-p3" }
  "VeloTime.Atmos" = { github_repository_id = 1507769946, repository = "agents/velotime-agent-atmos" }
}
