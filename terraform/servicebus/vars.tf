variable "basename" {
  default     = "velotime"
  description = "Basename to use when naming resources created by this configuration."
  type        = string
}

variable "location" {
  description = "Azure region for the Service Bus namespace."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the namespace (the Key Vault's)."
  type        = string
}

variable "sku" {
  default     = "Standard"
  description = "Service Bus tier. Topics and subscriptions need Standard or Premium."
  type        = string
}

variable "create_access_rules" {
  default     = true
  description = "Create the velotime (Listen, Send) and velotime-management (Manage) access rules and output their connection strings."
  type        = bool
}
