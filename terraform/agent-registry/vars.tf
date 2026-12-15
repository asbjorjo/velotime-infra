variable "enabled" {
  description = "Create the agent image registry. Off creates nothing."
  type        = bool
  default     = false
}

variable "basename" {
  type = string
}

variable "location" {
  description = "Azure region of the registry."
  type        = string
}

variable "resource_group_name" {
  type = string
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
