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

# Agent token signing rules (VeloTimer docs/agent-onboarding-plan.md). Only the Timing API holds their keys and signs
# one-hour SAS tokens with them: Send scoped to the agent topic, Listen scoped to one agent's control subscription.
# Rotating a key is the emergency stop for every agent. New in every environment, so created everywhere.
resource "azurerm_servicebus_namespace_authorization_rule" "agent_token_send" {
  name         = "agent-token-send"
  namespace_id = azurerm_servicebus_namespace.instance.id
  listen       = false
  send         = true
  manage       = false
}

resource "azurerm_servicebus_namespace_authorization_rule" "agent_token_listen" {
  name         = "agent-token-listen"
  namespace_id = azurerm_servicebus_namespace.instance.id
  listen       = true
  send         = false
  manage       = false
}
