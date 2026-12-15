variable "enabled" {
  description = "Use the agent image registry. Off creates nothing."
  type        = bool
  default     = false
}

variable "owner" {
  description = "This environment creates the shared registry, its scope map and the CI push identities; others find it by registry_name."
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
  description = "Vault that receives the registry ID, login server, image list and login prefix."
  type        = string
}

variable "repositories" {
  description = "Repository patterns the installation pull scope map covers; a trailing /* matches every repository under the prefix."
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

variable "push_repositories" {
  description = "Agent repositories whose CI pushes an image, by GitHub repository name (owner github_owner): its numeric repository ID (gh api repos/<owner>/<name> --jq .id) and the one image repository it may push, e.g. agents/velotime-agent-x2. Owner environment only."
  type = map(object({
    github_repository_id = number
    repository           = string
  }))
  default = {}

  validation {
    condition     = alltrue([for repository in values(var.push_repositories) : can(regex("^[a-z0-9]+([._/-][a-z0-9]+)*$", repository.repository))])
    error_message = "Each repository must be a lowercase registry path without a tag, e.g. agents/velotime-agent-x2."
  }
}

variable "push_environment" {
  description = "GitHub Actions environment the agent repositories' push job runs in; their federated credentials trust only it."
  type        = string
  default     = "agent-images"
}

variable "github_owner" {
  type    = string
  default = "asbjorjo"
}

variable "github_owner_id" {
  description = "Numeric ID of github_owner, for GitHub's immutable OIDC subject."
  type        = number
  default     = 514378
}

variable "examples_account_name" {
  description = "Storage account (3 to 24 lowercase letters and digits, globally unique) for the agents' public deploy examples: https://<name>.blob.core.windows.net/<image name>/. Owner environment only."
  type        = string
  default     = "velotimeagents"

  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.examples_account_name))
    error_message = "Storage account names are 3 to 24 lowercase letters and digits."
  }
}
