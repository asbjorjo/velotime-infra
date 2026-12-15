variable "basename" {
  description = "Instance base name derived from the deployment environment."
  type        = string
}

variable "zone" {
  description = "UpCloud zone for resource provisioning."
  type        = string
}

variable "network_gateway_plan" {
  default     = "essentials"
  description = "UpCloud plan for the NAT gateway."
  type        = string
}

variable "ip_network_range" {
  default     = "172.16.2.0/24"
  description = "CIDR range used by the cluster SDN network."
  type        = string
}

variable "cluster_plan" {
  default     = "dev-md"
  description = "UpCloud plan for the Kubernetes cluster control plane."
  type        = string
}

variable "cluster_node_groups" {
  default = {
    default = { plan = "CLOUDNATIVE-1xCPU-4GB", count = 3 }
  }
  description = "Fixed-size Kubernetes worker node groups, keyed by group name: UpCloud plan and node count for each."
  type = map(object({
    plan  = string
    count = number
  }))
}

variable "cluster_replay_node_plan" {
  default     = "CLOUDNATIVE-2xCPU-4GB"
  description = "UpCloud plan for the replay worker nodes."
  type        = string
}

variable "cluster_replay_node_group" {
  default     = false
  description = "Create the tainted replay node group, sized by the replay node sizer (production only)."
  type        = bool
}

variable "cache_plan" {
  default     = "1x1xCPU-1GB"
  description = "UpCloud plan for the cache instance."
  type        = string
}

variable "database_plan_compute" {
  default     = "rdb.development.1CPU-1GB"
  description = "UpCloud compute shape for the database instance."
  type        = string
}

variable "database_plan_node_count" {
  default     = 1
  description = "Number of nodes in the database plan."
  type        = number
}

variable "database_plan_storage_gib" {
  default     = 10
  description = "Database storage per node in GiB."
  type        = number
}

variable "database_plan_backups" {
  default     = "mini"
  description = "Backup tier for the database plan."
  type        = string
}

variable "database_velotime_pool_size" {
  description = "Server connections in the velotimedb PgBouncer pool. All pools together must fit within the plan's max_connections minus 3."
  type        = number
}

variable "database_keycloak_pool_size" {
  default     = 5
  description = "Server connections in the keycloak PgBouncer pool."
  type        = number
}

variable "ssh_keys" {
  description = "Authorized SSH public keys for cluster nodes."
  type        = list(string)
  sensitive   = true
}

variable "admin_ip_filter" {
  description = "IP addresses/CIDRs allowed to access the cluster control plane and cache instance."
  type        = list(string)
  sensitive   = true
}

variable "cache_db_username" {
  description = "Username for the cache database user."
  type        = string
  default     = "velotime"
  sensitive   = true
}

variable "database_username" {
  description = "Username for the database user."
  type        = string
  default     = "velotime"
  sensitive   = true
}

variable "keycloak_database_username" {
  description = "Username for the Keycloak database user."
  type        = string
  default     = "keycloak"
  sensitive   = true
}

variable "database_maintenance_window_dow" {
  default     = null
  description = "Database maintenance window day of week (lower case weekday name). Null keeps UpCloud's default."
  type        = string
}

variable "database_maintenance_window_time" {
  default     = null
  description = "Database maintenance window start in UTC (hh:mm:ss). Null keeps UpCloud's default."
  type        = string
}

variable "termination_protection" {
  description = "Protect resources from deletion and shutdown"
  type        = bool
  default     = false
}

variable "azure_location" {
  description = "Azure region for the Key Vault resource group."
  type        = string
}

variable "azure_eso_object_id" {
  description = "Azure AD object id of the External Secrets service principal, granted read-only access to the Key Vault."
  type        = string
}
variable "servicebus_location" {
  description = "Azure region for the Service Bus namespace."
  type        = string
}

variable "servicebus_sku" {
  default     = "Standard"
  description = "Service Bus tier (topics need Standard or Premium)."
  type        = string
}

variable "servicebus_import_existing" {
  default     = false
  description = "Import an existing velotime-<basename> namespace in velotime-infra-<basename> instead of creating it."
  type        = bool
}

variable "servicebus_manage_secrets" {
  default     = true
  description = "Create the namespace access rules and write velotime-messagebus and velotime-messagebus-management to the vault. False keeps hand-set credentials (development)."
  type        = bool
}

variable "dns_resource_group_name" {
  default     = "velotime-rg-noe"
  description = "Azure resource group of the public DNS zones (veloti.me, skati.me), created by hand."
  type        = string
}

variable "skating_dns_zone" {
  default     = "skati.me"
  description = "Azure DNS zone of the skating host."
  type        = string
}

variable "gateway_floating_ip" {
  default     = false
  description = "Give the gateway load balancer a Terraform-owned floating IPv4 (release_policy keep) and point the skati.me and veloti.me apex A records at it; false (development) creates none."
  type        = bool
}

variable "velotime_dns_zone" {
  default     = "veloti.me"
  description = "Azure DNS zone of the main VeloTime host (VeloTimer v1's domain until the cut-over)."
  type        = string
}

variable "azure_federation_issuer" {
  default     = "https://auth.invalid/realms/velotime"
  description = "Keycloak realm issuer that azure_federated_identities trust (exactly the tokens' iss, no trailing slash)."
  type        = string
}

variable "azure_federated_identities" {
  default     = {}
  description = "Keycloak-brokered managed identities by key (VeloTimer docs/azure-workload-identity-plan.md): subject is the Keycloak client ID, servicebus_roles the data roles on the namespace."
  type = map(object({
    subject          = string
    servicebus_roles = list(string)
  }))
}

variable "email_domain" {
  default     = ""
  description = "Transactional email sending domain under velotime_dns_zone (terraform/email, Scaleway TEM); empty sends no email and needs no Scaleway credentials."
  type        = string
}

variable "agent_registry_enabled" {
  default     = false
  description = "Create the agent image registry (terraform/agent-registry, VeloTimer docs/agent-registry-access-plan.md)."
  type        = bool
}

variable "agent_registry_owner" {
  default     = false
  description = "This environment creates the shared agent image registry (production); the others use it."
  type        = bool
}

variable "agent_registry_token_prefix" {
  default     = "agent-"
  description = "Prefix of this environment's installation login names in the shared agent image registry."
  type        = string
}

variable "agent_registry_push_repositories" {
  default     = {}
  description = "Agent repositories whose CI pushes to the agent image registry through GitHub OIDC, by GitHub repository name: numeric repository ID and the image repository it may push. Owner environment only."
  type = map(object({
    github_repository_id = number
    repository           = string
  }))
}

variable "agent_registry_images" {
  default     = []
  description = "Agent image repositories shown to admins next to installation registry logins, e.g. agents/velotime-agent-x2."
  type        = list(string)
}
