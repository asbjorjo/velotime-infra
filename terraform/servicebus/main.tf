# The VeloTime message bus. Topics and subscriptions are not managed here: the chart's topology Job
# reconciles them from topology.json (see "Message bus topology" in the VeloTimer README).
resource "azurerm_servicebus_namespace" "instance" {
  name                = "velotime-${var.basename}"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = var.sku

  tags = {
    managedBy = "terraform"
    project   = var.basename
  }

  # The namespace holds every queued message; a plan that would replace it must fail instead.
  lifecycle {
    prevent_destroy = true
  }
}

# Runtime credential for the services and agents (velotime-messagebus in the vault).
resource "azurerm_servicebus_namespace_authorization_rule" "runtime" {
  count = var.create_access_rules ? 1 : 0

  name         = "velotime"
  namespace_id = azurerm_servicebus_namespace.instance.id
  listen       = true
  send         = true
  manage       = false
}

# Topology Job and KEDA credential (velotime-messagebus-management in the vault). Manage needs Listen and Send.
resource "azurerm_servicebus_namespace_authorization_rule" "management" {
  count = var.create_access_rules ? 1 : 0

  name         = "velotime-management"
  namespace_id = azurerm_servicebus_namespace.instance.id
  listen       = true
  send         = true
  manage       = true
}
