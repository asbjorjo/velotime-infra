terraform {
  backend "s3" {
    key                         = "velotime-infra/terraform.tfstate"
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_requesting_account_id  = true
  }

  required_providers {
    upcloud = {
      source  = "UpCloudLtd/upcloud"
      version = ">= 5.46.0"
    }
    azuread = {
      source  = "hashicorp/azuread"
      version = "~> 3.10"
    }
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.11"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
    postgresql = {
      source  = "cyrilgdn/postgresql"
      version = "~> 1.27"
    }
  }
}

provider "azurerm" {
  features {}

  use_oidc = true
}

# Reads the same ARM_CLIENT_ID / ARM_TENANT_ID / ARM_USE_OIDC environment as azurerm. The deploy identity needs the
# Microsoft Graph application permission Application.ReadWrite.OwnedBy to create the DNS application (terraform/dns-identity).
provider "azuread" {
  use_oidc = true
}
