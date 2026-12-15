# Transactional email through Scaleway Transactional Email (TEM), sent from a subdomain of our own DNS zone
# (VeloTimer issue: password resets and verification from Keycloak first, application notifications later).
#
# Everything lives in one Scaleway Project per environment. A dedicated IAM application may only send mail in that
# Project; its API key is the SMTP password (the SMTP user is the Project ID), and both land in Key Vault for
# External Secrets. The DNS records go in Azure DNS by Terraform, not external-dns, which never touches them.
# Nothing is created while domain is empty.

locals {
  enabled = var.domain != ""
  count   = local.enabled ? 1 : 0

  # Record names relative to the Azure zone: "mail.development" for mail.development.veloti.me.
  subdomain = trimsuffix(var.domain, ".${var.dns_zone}")
  from      = "${var.sender_local_part}@${var.domain}"
}

resource "scaleway_account_project" "email" {
  count = local.count

  name        = "velotime-${var.basename}"
  description = "VeloTime ${var.basename}: transactional email (managed by velotime-infra Terraform)."
}

# TEM refuses domains in a Project without an offer subscription ("No active offer subscription for the project"), and
# the provider has no resource for it. Subscribe the new Project to the pay-as-you-go Essential offer through the API,
# with the deploy job's SCW_SECRET_KEY; a Project that already has an offer is left as it is.
resource "terraform_data" "tem_offer" {
  count = local.enabled && var.subscribe_tem_offer ? 1 : 0

  triggers_replace = [scaleway_account_project.email[0].id]

  provisioner "local-exec" {
    interpreter = ["/bin/sh", "-c"]
    environment = {
      PROJECT_ID = scaleway_account_project.email[0].id
      OFFER      = "essential"
    }
    command = <<-EOT
      set -eu
      api="https://api.scaleway.com/transactional-email/v1alpha1/regions/fr-par/offer-subscriptions"
      current=$(curl -sS -H "X-Auth-Token: $SCW_SECRET_KEY" "$api?project_id=$PROJECT_ID" || true)
      case "$current" in
        *'"offer_name":"essential"'*|*'"offer_name":"scale"'*) echo "TEM offer already active"; exit 0 ;;
      esac
      curl -fsS -X PATCH -H "X-Auth-Token: $SCW_SECRET_KEY" -H "Content-Type: application/json" \
        -d "{\"project_id\":\"$PROJECT_ID\",\"name\":\"$OFFER\"}" "$api" > /dev/null
      echo "TEM $OFFER offer subscribed"
    EOT
  }
}

resource "scaleway_tem_domain" "email" {
  count = local.count

  name       = var.domain
  accept_tos = true
  project_id = scaleway_account_project.email[0].id

  depends_on = [terraform_data.tem_offer]
}

locals {
  # TEM names records either relative to the sending domain or fully qualified; reduce both to a name under it.
  dkim_label  = local.enabled ? trimsuffix(trimsuffix(trimsuffix(scaleway_tem_domain.email[0].dkim_name, "."), var.domain), ".") : ""
  dmarc_label = local.enabled && try(scaleway_tem_domain.email[0].dmarc_name, "") != "" ? trimsuffix(trimsuffix(trimsuffix(scaleway_tem_domain.email[0].dmarc_name, "."), var.domain), ".") : "_dmarc"
  spf_value   = local.enabled ? (scaleway_tem_domain.email[0].spf_value != "" ? scaleway_tem_domain.email[0].spf_value : "v=spf1 ${scaleway_tem_domain.email[0].spf_config} -all") : ""
}

resource "azurerm_dns_txt_record" "spf" {
  count = local.count

  name                = local.subdomain
  zone_name           = var.dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 3600

  record {
    value = local.spf_value
  }
}

resource "azurerm_dns_txt_record" "dkim" {
  count = local.count

  name                = "${local.dkim_label}.${local.subdomain}"
  zone_name           = var.dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 3600

  record {
    value = scaleway_tem_domain.email[0].dkim_config
  }
}

resource "azurerm_dns_txt_record" "dmarc" {
  count = local.count

  name                = "${local.dmarc_label}.${local.subdomain}"
  zone_name           = var.dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 3600

  record {
    value = var.dmarc_policy
  }
}

# Scaleway's blackhole MX: receivers trust a sending domain that has an MX record, and bounces go nowhere we read.
# The count stays on known values: the MX host is only known once TEM has the domain.
resource "azurerm_dns_mx_record" "blackhole" {
  count = local.count

  name                = local.subdomain
  zone_name           = var.dns_zone
  resource_group_name = var.dns_resource_group_name
  ttl                 = 3600

  record {
    preference = scaleway_tem_domain.email[0].mx_priority > 0 ? scaleway_tem_domain.email[0].mx_priority : 10
    exchange   = coalesce(scaleway_tem_domain.email[0].mx_config, scaleway_tem_domain.email[0].mx_blackhole)
  }
}

resource "scaleway_iam_application" "sender" {
  count = local.count

  name        = "velotime-${var.basename}-email"
  description = "Sends VeloTime ${var.basename} transactional email (SMTP and API); managed by velotime-infra Terraform."
}

resource "scaleway_iam_policy" "sender" {
  count = local.count

  name           = "velotime-${var.basename}-email"
  description    = "Send-only access to Transactional Email in the velotime-${var.basename} Project."
  application_id = scaleway_iam_application.sender[0].id

  rule {
    project_ids          = [scaleway_account_project.email[0].id]
    permission_set_names = ["TransactionalEmailEmailSmtpCreate", "TransactionalEmailEmailApiCreate"]
  }
}

# The organization caps API keys at one year and sets that expiry itself when a key has none, which then shows as a
# change that forces a new key on every apply (and a stale password in Keycloak until the next sync). Set the expiry
# here instead: a new key on the first apply after 300 days, valid for 60 more days, so it never lapses between
# applies and stays inside the one-year cap.
resource "time_rotating" "sender_key" {
  count = local.count

  rotation_days = 300
}

resource "scaleway_iam_api_key" "sender" {
  count = local.count

  application_id     = scaleway_iam_application.sender[0].id
  default_project_id = scaleway_account_project.email[0].id
  description        = "SMTP password for VeloTime ${var.basename} (Key Vault velotime-smtp-password)."
  expires_at         = timeadd(time_rotating.sender_key[0].rotation_rfc3339, "1440h")
}

locals {
  smtp_secrets = local.enabled ? {
    "velotime-smtp-host"     = scaleway_tem_domain.email[0].smtp_host != "" ? scaleway_tem_domain.email[0].smtp_host : "smtp.tem.scaleway.com"
    "velotime-smtp-port"     = "587"
    "velotime-smtp-username" = scaleway_account_project.email[0].id
    "velotime-smtp-from"     = local.from
  } : {}
}

resource "azurerm_key_vault_secret" "smtp" {
  for_each = toset(keys(local.smtp_secrets))

  name         = each.key
  value        = local.smtp_secrets[each.key]
  key_vault_id = var.key_vault_id
}

resource "azurerm_key_vault_secret" "smtp_password" {
  count = local.count

  name         = "velotime-smtp-password"
  value        = scaleway_iam_api_key.sender[0].secret_key
  key_vault_id = var.key_vault_id
}
