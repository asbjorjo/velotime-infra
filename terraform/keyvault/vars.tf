variable "basename" {
  default     = "velotime"
  description = "Basename to use when naming resources created by this configuration."
  type        = string
}

variable "location" {
  description = "Azure region for the resource group and Key Vault."
  type        = string
}

variable "eso_principal_object_id" {
  description = "Azure AD object id of the External Secrets service principal, granted read-only access to the vault."
  type        = string
}

variable "cache_host" {
  description = "Cache instance host, stored in the vault as velotime-cache-host."
  type        = string
}

variable "cache_port" {
  description = "Cache instance port, stored in the vault as velotime-cache-port."
  type        = string
}

variable "cache_username" {
  description = "Cache admin username, stored in the vault as velotime-cache-username."
  type        = string
  sensitive   = true
}

variable "cache_password" {
  description = "Cache admin password, stored in the vault as velotime-cache-password."
  type        = string
  sensitive   = true
}

variable "database_host" {
  description = "Database instance host, stored in the vault as velotime-database-host."
  type        = string
}

variable "database_port" {
  description = "Database instance port, stored in the vault as velotime-database-port."
  type        = string
}

variable "database_pool_port" {
  description = "PgBouncer pool port for velotimedb, stored in the vault as velotime-database-pool-port."
  type        = string
}

variable "database_pool_name" {
  description = "PgBouncer pool name for velotimedb (the database name clients use), stored in the vault as velotime-database-pool-name."
  type        = string
}

variable "keycloak_database_pool_port" {
  description = "PgBouncer pool port for the Keycloak database, stored in the vault as keycloak-database-pool-port."
  type        = string
}

variable "keycloak_database_pool_name" {
  description = "PgBouncer pool name for the Keycloak database, stored in the vault as keycloak-database-pool-name."
  type        = string
}

variable "database_admin_database" {
  description = "Database instance's admin maintenance database, stored in the vault as velotime-database-admin-database."
  type        = string
}

variable "database_admin_username" {
  description = "Database admin username, stored in the vault as velotime-database-admin-username."
  type        = string
  sensitive   = true
}

variable "database_admin_password" {
  description = "Database admin password, stored in the vault as velotime-database-admin-password."
  type        = string
  sensitive   = true
}

variable "database_username" {
  description = "Database admin username, stored in the vault as velotime-database-user."
  type        = string
  sensitive   = true
}

variable "database_password" {
  description = "Database admin password, stored in the vault as velotime-database-password."
  type        = string
  sensitive   = true
}

variable "keycloak_database_host" {
  description = "Keycloak database host, stored in the vault as keycloak-database-host."
  type        = string
}

variable "keycloak_database_port" {
  description = "Keycloak database port, stored in the vault as keycloak-database-port."
  type        = string
}

variable "keycloak_database_name" {
  description = "Keycloak database name, stored in the vault as keycloak-database-name."
  type        = string
}

variable "keycloak_database_username" {
  description = "Keycloak database username, stored in the vault as keycloak-database-user."
  type        = string
  sensitive   = true
}

variable "keycloak_database_admin_database" {
  description = "Database instance's admin maintenance database, stored in the vault as keycloak-database-admin-database."
  type        = string
}

variable "keycloak_database_admin_username" {
  description = "Database instance admin/superuser username, stored in the vault as keycloak-database-admin-user."
  type        = string
  sensitive   = true
}

variable "keycloak_database_admin_password" {
  description = "Database instance admin/superuser password, stored in the vault as keycloak-database-admin-password."
  type        = string
  sensitive   = true
}

variable "keycloak_database_password" {
  description = "Keycloak database password, stored in the vault as keycloak-database-password."
  type        = string
  sensitive   = true
}

variable "termination_protection" {
  description = "Protect resources from deletion and shutdown"
  type        = bool
  default     = false
}

variable "write_messagebus_secrets" {
  default     = false
  description = "Write velotime-messagebus and velotime-messagebus-management from the Terraform-managed namespace. Leave false where they were set by hand (development)."
  type        = bool
}

variable "messagebus_connection_string" {
  default     = null
  description = "Runtime Service Bus connection string (Listen, Send), stored in the vault as velotime-messagebus."
  type        = string
  sensitive   = true
}

variable "messagebus_management_connection_string" {
  default     = null
  description = "Manage-rights Service Bus connection string, stored in the vault as velotime-messagebus-management."
  type        = string
  sensitive   = true
}

variable "agent_token_send_connection_string" {
  description = "Connection string of the agent-token-send rule (Send only), stored in the vault as velotime-agent-token-send."
  type        = string
  sensitive   = true
}

variable "agent_token_listen_connection_string" {
  description = "Connection string of the agent-token-listen rule (Listen only), stored in the vault as velotime-agent-token-listen."
  type        = string
  sensitive   = true
}

variable "kubernetes_cluster_id" {
  description = "UUID of the UKS cluster, stored in the vault as upcloud-cluster-id for the production replay node sizer."
  type        = string
}

variable "dns_tenant_id" {
  description = "Tenant of the DNS service principal, stored in the vault as velotime-dns-azure-tenant-id."
  type        = string
}

variable "dns_subscription_id" {
  description = "Subscription of the DNS zones, stored in the vault as velotime-dns-azure-subscription-id."
  type        = string
}

variable "dns_resource_group_name" {
  description = "Resource group of the DNS zones, stored in the vault as velotime-dns-azure-resource-group."
  type        = string
}

variable "dns_client_id" {
  description = "Client ID of the DNS service principal, stored in the vault as velotime-dns-azure-client-id."
  type        = string
}

variable "write_gateway_ipv4" {
  default     = false
  description = "Write the gateway floating IPv4 to the vault as velotime-gateway-ipv4 (production)."
  type        = bool
}

variable "gateway_ipv4" {
  default     = ""
  description = "Gateway load balancer floating IPv4, stored as velotime-gateway-ipv4 when write_gateway_ipv4 is set."
  type        = string
}
