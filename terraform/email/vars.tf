variable "basename" {
  type        = string
  description = "Environment name; names the Scaleway Project, the sending application and its policy."
}

variable "domain" {
  type        = string
  description = "Sending domain, a subdomain of dns_zone (for example mail.veloti.me). Empty creates nothing."
  default     = ""

  validation {
    condition     = var.domain == "" || endswith(var.domain, ".${var.dns_zone}")
    error_message = "The sending domain must be a subdomain of dns_zone."
  }
}

variable "sender_local_part" {
  type        = string
  description = "Local part of the From address (<local part>@<domain>)."
  default     = "no-reply"
}

variable "dns_zone" {
  type        = string
  description = "Azure DNS zone that holds the sending domain's records."
}

variable "dns_resource_group_name" {
  type        = string
  description = "Resource group of dns_zone."
}

variable "key_vault_id" {
  type        = string
  description = "Vault that receives the velotime-smtp-* secrets."
}

variable "dmarc_policy" {
  type        = string
  description = "DMARC record for the sending domain. Starts at p=none; tighten to quarantine once reports are clean."
  default     = "v=DMARC1; p=none"
}

variable "subscribe_tem_offer" {
  type        = bool
  description = "Subscribe the Project to TEM's Essential offer through the API (needs curl and SCW_SECRET_KEY). Tests turn it off."
  default     = true
}
