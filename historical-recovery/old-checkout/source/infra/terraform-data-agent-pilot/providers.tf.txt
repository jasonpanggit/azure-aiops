terraform {
  required_version = ">= 1.9, < 2.0"

  # Configure a separate, approved private backend before any initialization.
  backend "azurerm" {}

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "= 5.2.0"
    }
  }
}

provider "azurerm" {
  features {}
}
