output "client_ids" {
  value = { for key, identity in azurerm_user_assigned_identity.instance : key => identity.client_id }
}

output "principal_ids" {
  value = { for key, identity in azurerm_user_assigned_identity.instance : key => identity.principal_id }
}
