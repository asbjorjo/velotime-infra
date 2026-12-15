mock_provider "azurerm" {}

mock_provider "time" {
  mock_resource "time_rotating" {
    defaults = {
      rotation_rfc3339 = "2027-10-10T00:00:00Z"
    }
  }
}

mock_provider "scaleway" {
  mock_resource "scaleway_account_project" {
    defaults = {
      id = "11111111-1111-1111-1111-111111111111"
    }
  }

  # TEM may name records fully qualified; the module must reduce them to names under the zone.
  mock_resource "scaleway_tem_domain" {
    defaults = {
      dkim_name   = "11111111-1111-1111-1111-111111111111._domainkey.mail.test.example.test"
      dkim_config = "v=DKIM1; h=sha256; k=rsa; p=TESTKEY"
      dmarc_name  = "_dmarc.mail.test.example.test"
      spf_value   = "v=spf1 include:_spf.tem.scaleway.com -all"
      spf_config  = "include:_spf.tem.scaleway.com"
      mx_config   = "blackhole.tem.scaleway.com."
      mx_priority = 10
      smtp_host   = "smtp.tem.scaleway.com"
    }
  }

  mock_resource "scaleway_iam_application" {
    defaults = {
      id = "33333333-3333-3333-3333-333333333333"
    }
  }

  mock_resource "scaleway_iam_api_key" {
    defaults = {
      secret_key = "22222222-2222-2222-2222-222222222222"
    }
  }
}

variables {
  basename                = "test"
  dns_zone                = "example.test"
  dns_resource_group_name = "velotime-rg-test"
  # The offer subscription calls the Scaleway API from a provisioner, which the mocks cannot stand in for.
  subscribe_tem_offer = false
  key_vault_id        = "/subscriptions/00000000-0000-0000-0000-000000000003/resourceGroups/velotime-infra-test/providers/Microsoft.KeyVault/vaults/velotime-test"
}

run "off_without_a_domain" {
  command = plan

  assert {
    condition     = length(scaleway_tem_domain.email) == 0 && length(azurerm_key_vault_secret.smtp) == 0 && length(azurerm_dns_txt_record.spf) == 0
    error_message = "An environment without email_domain must create nothing."
  }

  assert {
    condition     = output.from == null
    error_message = "No From address without a domain."
  }
}

run "rejects_a_domain_outside_the_zone" {
  command = plan

  variables {
    domain = "mail.other.test"
  }

  expect_failures = [var.domain]
}

run "sends_from_the_subdomain" {
  command = apply

  variables {
    domain = "mail.test.example.test"
  }

  assert {
    condition     = azurerm_dns_txt_record.spf[0].name == "mail.test" && one(azurerm_dns_txt_record.spf[0].record).value == "v=spf1 include:_spf.tem.scaleway.com -all"
    error_message = "SPF belongs on the sending subdomain, not the zone apex."
  }

  assert {
    condition     = azurerm_dns_txt_record.dkim[0].name == "11111111-1111-1111-1111-111111111111._domainkey.mail.test"
    error_message = "DKIM record name must be relative to the zone."
  }

  assert {
    condition     = azurerm_dns_txt_record.dmarc[0].name == "_dmarc.mail.test" && one(azurerm_dns_txt_record.dmarc[0].record).value == "v=DMARC1; p=none"
    error_message = "DMARC starts at p=none on the sending subdomain."
  }

  assert {
    condition     = azurerm_dns_mx_record.blackhole[0].name == "mail.test"
    error_message = "The blackhole MX belongs on the sending subdomain."
  }

  assert {
    condition     = toset(scaleway_iam_policy.sender[0].rule[0].permission_set_names) == toset(["TransactionalEmailEmailSmtpCreate", "TransactionalEmailEmailApiCreate"])
    error_message = "The sending application may only send mail."
  }

  assert {
    condition     = scaleway_iam_api_key.sender[0].expires_at == "2027-12-09T00:00:00Z"
    error_message = "The API key must carry its own expiry, 60 days after its rotation date, or the organization's cap replaces it on every apply."
  }

  assert {
    condition = (
      azurerm_key_vault_secret.smtp["velotime-smtp-username"].value == "11111111-1111-1111-1111-111111111111" &&
      azurerm_key_vault_secret.smtp["velotime-smtp-from"].value == "no-reply@mail.test.example.test" &&
      azurerm_key_vault_secret.smtp["velotime-smtp-port"].value == "587" &&
      azurerm_key_vault_secret.smtp_password[0].value == "22222222-2222-2222-2222-222222222222"
    )
    error_message = "Key Vault must hold the SMTP user (Project ID), password (API key), port and From address."
  }
}

run "accepts_relative_record_names" {
  command = apply

  variables {
    domain = "mail.test.example.test"
  }

  override_resource {
    target = scaleway_tem_domain.email
    values = {
      dkim_name    = "abc._domainkey"
      dkim_config  = "v=DKIM1; p=KEY"
      dmarc_name   = ""
      spf_value    = ""
      spf_config   = "include:_spf.tem.scaleway.com"
      mx_config    = ""
      mx_blackhole = "blackhole.tem.scaleway.com"
      mx_priority  = 0
      smtp_host    = ""
    }
  }

  assert {
    condition     = azurerm_dns_txt_record.dkim[0].name == "abc._domainkey.mail.test" && azurerm_dns_txt_record.dmarc[0].name == "_dmarc.mail.test"
    error_message = "Relative names must land under the sending subdomain."
  }

  assert {
    condition     = one(azurerm_dns_txt_record.spf[0].record).value == "v=spf1 include:_spf.tem.scaleway.com -all"
    error_message = "SPF falls back to the include snippet."
  }

  assert {
    condition     = one(azurerm_dns_mx_record.blackhole[0].record).exchange == "blackhole.tem.scaleway.com" && tostring(one(azurerm_dns_mx_record.blackhole[0].record).preference) == "10"
    error_message = "The MX falls back to TEM's blackhole host at priority 10."
  }

  assert {
    condition     = azurerm_key_vault_secret.smtp["velotime-smtp-host"].value == "smtp.tem.scaleway.com"
    error_message = "The SMTP host falls back to Scaleway's."
  }
}
