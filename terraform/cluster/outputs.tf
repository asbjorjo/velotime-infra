output "cluster_id" {
  value = upcloud_kubernetes_cluster.instance.id
}

output "host" {
  value = data.upcloud_kubernetes_cluster.instance.host
}

output "cluster_ca_certificate" {
  value     = data.upcloud_kubernetes_cluster.instance.cluster_ca_certificate
  sensitive = true
}

output "client_certificate" {
  value     = data.upcloud_kubernetes_cluster.instance.client_certificate
  sensitive = true
}

output "client_key" {
  value     = data.upcloud_kubernetes_cluster.instance.client_key
  sensitive = true
}

output "node_group_names" {
  description = "Names of the worker node groups (the replay group excluded)."
  value       = sort([for group in upcloud_kubernetes_node_group.group : group.name])
}

output "replay_node_group_name" {
  description = "Name of the replay node group, or null when the environment has none."
  value       = one(upcloud_kubernetes_node_group.replay[*].name)
}
