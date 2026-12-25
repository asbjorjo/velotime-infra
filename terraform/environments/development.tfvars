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
# 1 x Starter 4 vCPU/8 GB (owner, 2026-12-11): ~EUR 20 a month (disk included) instead of ~EUR 29 for the old `default`
# group of 2 x Cloud Native 1 vCPU/4 GB. One node means node upgrades and replacements take development down for a
# few minutes.
cluster_node_groups = {
  main = { plan = "STARTER-4xCPU-8GB", count = 1 }
}

# Keycloak-brokered Azure identity prototype (VeloTimer docs/azure-workload-identity-plan.md): the Statistics processor
# reaches Service Bus without the SAS connection string. The Keycloak client comes from keycloak-admin-bootstrap.
azure_federation_issuer = "https://auth.development.veloti.me/realms/velotime"
azure_federated_identities = {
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

# Transactional email (terraform/email): Scaleway TEM sending from no-reply@mail.development.veloti.me. Keycloak reads
# the velotime-smtp-* vault secrets (keycloak-realm-email in keycloak-admin-bootstrap).
email_domain = "mail.development.veloti.me"

# Agent image registry (VeloTimer docs/agent-registry-access-plan.md): operators pull agent images with a pull-only
# login per installation, issued on its Agent access tab. Production owns the one registry; development picks it up
# on its first apply after production's. List the agent repositories (under agents/) in agent_registry_images, with the tag to run (alpha on
# development, latest on production), so admins see what each login can pull.
agent_registry_enabled      = true
agent_registry_owner        = false
agent_registry_token_prefix = "agent-dev-"
agent_registry_images       = ["agents/velotime-agent-x2:alpha", "agents/velotime-agent-p3:alpha", "agents/velotime-agent-atmos:alpha"]
