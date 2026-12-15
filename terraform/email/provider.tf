terraform {
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.11"
    }
    time = {
      source  = "hashicorp/time"
      version = "~> 0.11"
    }
    scaleway = {
      source  = "scaleway/scaleway"
      version = "~> 2.94"
    }
  }
}
