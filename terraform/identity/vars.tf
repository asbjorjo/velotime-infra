variable "basename" {
  type = string
}

variable "location" {
  description = "Azure region of the managed identities."
  type        = string
}

variable "resource_group_name" {
  type = string
}

variable "key_vault_id" {
  description = "Vault that receives each identity's client ID and the tenant ID."
  type        = string
}

variable "servicebus_namespace_id" {
  type = string
}

variable "issuer" {
  description = "Keycloak realm issuer the federated credentials trust, e.g. https://auth.development.veloti.me/realms/velotime."
  type        = string

  validation {
    condition     = startswith(var.issuer, "https://") && !endswith(var.issuer, "/")
    error_message = "The issuer must be the realm's https URL exactly as Keycloak writes it into iss, without a trailing slash."
  }
}

variable "identities" {
  description = "Managed identities by key. subject is the Keycloak client ID (the sub of its tokens); servicebus_roles are Azure built-in roles on the namespace."
  type = map(object({
    subject          = string
    servicebus_roles = list(string)
  }))

  validation {
    condition = alltrue(flatten([
      for identity in values(var.identities) : [
        for role in identity.servicebus_roles :
        contains(["Azure Service Bus Data Sender", "Azure Service Bus Data Receiver", "Azure Service Bus Data Owner"], role)
      ]
    ]))
    error_message = "Service Bus roles must be Azure Service Bus Data Sender, Receiver or Owner."
  }
}
