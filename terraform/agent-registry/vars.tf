variable "enabled" {
  description = "Use the agent image registry. Off creates nothing."
  type        = bool
  default     = false
}

variable "owner" {
  description = "This environment creates the shared registry, its scope maps and the CI push token; others find it by registry_name."
  type        = bool
  default     = false
}

variable "registry_name" {
  description = "The shared registry's name (alphanumeric, globally unique): <name>.azurecr.io."
  type        = string
  default     = "velotimeagents"
}

variable "registry_resource_group_name" {
  description = "Resource group of the shared registry, for environments that do not own it."
  type        = string
  default     = "velotime-infra-production"
}

variable "token_prefix" {
  description = "Prefix of this environment's installation login names: <prefix><installation id without dashes>."
  type        = string
  default     = "agent-"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,16}-$", var.token_prefix))
    error_message = "The prefix must be 2 to 18 lowercase letters, digits and dashes, start with a letter and end with a dash (token names are at most 50 characters)."
  }
}

variable "basename" {
  type = string
}

variable "location" {
  description = "Azure region of the registry."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group the owning environment creates the registry in."
  type        = string
}

variable "key_vault_id" {
  description = "Vault that receives the registry ID, login server, image list and CI push password."
  type        = string
}

variable "repositories" {
  description = "Repository patterns the pull and push scope maps cover; a trailing /* matches every repository under the prefix."
  type        = list(string)
  default     = ["agents/*"]

  validation {
    condition     = length(var.repositories) > 0 && alltrue([for repository in var.repositories : can(regex("^[a-z0-9]+([._/-][a-z0-9]+)*(/\\*)?$", repository))])
    error_message = "Repositories must be lowercase registry paths, optionally ending in /*."
  }
}

variable "images" {
  description = "Images shown to admins on the Agent access tab, with the tag to run, e.g. agents/velotime-agent-x2:latest. Display only."
  type        = list(string)
  default     = []
}

variable "assign_login_manager" {
  description = "Give login_manager_principal_id the login manager role. A separate flag, because a new identity's principal ID is unknown at plan time."
  type        = bool
  default     = false
}

variable "login_manager_principal_id" {
  description = "Principal ID of the Timing API's managed identity, which manages installation logins."
  type        = string
  default     = null
}
