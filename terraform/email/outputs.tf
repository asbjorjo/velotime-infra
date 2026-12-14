output "from" {
  description = "From address for transactional email, or null when email is off."
  value       = local.enabled ? local.from : null
}

output "project_id" {
  description = "Scaleway Project that holds the sending domain (also the SMTP user), or null when email is off."
  value       = local.enabled ? scaleway_account_project.email[0].id : null
}
