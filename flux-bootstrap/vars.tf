variable "environment" {
  description = "GitHub Actions deployment environment name; used as the clusters/<environment> folder name for Flux sync."
  type        = string
}

variable "flux_bootstrap_revision" {
  default     = 1
  description = "Revision number to manually trigger a Flux bootstrap re-run."
  type        = number
}

variable "azure_client_id" {
  description = "Client (application) ID used by the External Secrets Azure Key Vault ClusterSecretStore."
  type        = string
  default     = null
}

variable "azure_client_secret" {
  description = "Client secret used by the External Secrets Azure Key Vault ClusterSecretStore."
  type        = string
  sensitive   = true
  default     = null
}
