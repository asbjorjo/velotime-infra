variable "basename" {
  type = string
}

variable "location" {
  description = "Azure region of the rotation identity."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group of the rotation identity (the environment's infra group)."
  type        = string
}

variable "dns_resource_group_name" {
  description = "Resource group of the public DNS zones. The service principal reads it (external-dns lists zones there)."
  type        = string
}

variable "dns_zones" {
  description = "DNS zones the service principal may change (DNS Zone Contributor), e.g. veloti.me and skati.me."
  type        = set(string)
}

variable "client_secret_vault_secret_id" {
  description = "Versionless ARM ID of the vault secret that holds the current client secret. Only the rotation identity writes its value."
  type        = string
}

variable "github_owner" {
  default     = "asbjorjo"
  description = "Owner of the repository whose DNS secret rotation workflow signs in as the rotation identity."
  type        = string
}

variable "github_owner_id" {
  default     = 514378
  description = "Immutable numeric ID of github_owner (GitHub's immutable OIDC subject)."
  type        = number
}

variable "github_repository" {
  default     = "velotime-infra"
  description = "Repository whose DNS secret rotation workflow signs in as the rotation identity."
  type        = string
}

variable "github_repository_id" {
  default     = 1368685034
  description = "Immutable numeric ID of github_repository (GitHub's immutable OIDC subject)."
  type        = number
}
