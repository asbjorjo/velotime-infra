# Create a cluster
resource "upcloud_kubernetes_cluster" "instance" {
  name                    = "${var.basename}-cluster"
  network                 = var.network
  zone                    = var.zone
  private_node_groups     = true
  depends_on              = [var.gateway]
  control_plane_ip_filter = var.admin_ip_filter
  plan                    = var.plan

  labels = {
    managedBy = "terraform"
    project   = var.basename
  }
}

# Worker node groups, one per entry in var.node_groups (keyed by group name). They are fixed size: nothing
# autoscales them (owner, 2026-12-10); change the count in the environment's tfvars to resize a group. UpCloud
# can't change a node group's plan in place, so moving to another plan means adding a group under a new name,
# draining the old group's nodes and then removing its entry (README, Production replay nodes).
resource "upcloud_kubernetes_node_group" "group" {
  for_each = var.node_groups

  name = each.key

  // All nodes in this group will be joined to this cluster
  cluster = upcloud_kubernetes_cluster.instance.id

  node_count = each.value.count

  // Plan for each node; you can check available plans with upcloud CLI tool (`upctl server plans`) or by making a call to API (https://developers.upcloud.com/1.3/7-plans/)
  plan = each.value.plan

  // Cloud Native plans come without storage; Starter and other plans include their own disk.
  dynamic "cloud_native_plan" {
    for_each = startswith(each.value.plan, "CLOUDNATIVE") ? [1] : []

    content {
      storage_tier = "standard"
      storage_size = 20
    }
  }

  // With `anti_affinity` set to true, UKS will attempt to deploy nodes in this group to different compute hosts
  anti_affinity = true

  // Each node carries the group name as velotime.app/node-pool, so its nodes can be selected, cordoned and drained
  // together. The original `default` group was created without it and keeps its labels: a label change would
  // replace the group, and with it every node at once.
  labels = merge(
    {
      managedBy = "terraform"
      project   = var.basename
    },
    { for key, value in { "velotime.app/node-pool" = each.key } : key => value if each.key != "default" },
  )

  // Each node in this group will have keys defined in this list configured as authorized keys (for "debian" user)
  ssh_keys = var.ssh_keys
}

# The single default group became the "default" entry of var.node_groups.
moved {
  from = upcloud_kubernetes_node_group.group
  to   = upcloud_kubernetes_node_group.group["default"]
}

# UpCloud can't change a node group's plan in place. The replay group holds no state and is empty while idle, so a
# new replay_node_plan replaces it outright (apply while no replay runs).
resource "terraform_data" "replay_node_plan" {
  input = var.replay_node_plan
}

# Production's replay node group: only pods that tolerate the replay taint and select the replay label run here
# (the Timing and Statistics replay lanes; production HelmRelease post-renderer). It starts empty and the replay
# node sizer (clusters/production/replay-nodes) sets its size between 0 and 2 nodes while replay pods
# exist, so Terraform ignores later node_count changes.
resource "upcloud_kubernetes_node_group" "replay" {
  count = var.replay_node_group ? 1 : 0

  name    = "replay"
  cluster = upcloud_kubernetes_cluster.instance.id

  node_count = 0

  plan = var.replay_node_plan

  dynamic "cloud_native_plan" {
    for_each = startswith(var.replay_node_plan, "CLOUDNATIVE") ? [1] : []

    content {
      storage_tier = "standard"
      storage_size = 20
    }
  }

  anti_affinity = true

  labels = {
    managedBy                = "terraform"
    project                  = var.basename
    "velotime.app/node-pool" = "replay"
  }

  // Keeps every other workload off the replay nodes, so the sizer can remove them as soon as replays stop.
  // DaemonSets that should run here (Cilium does) need a matching toleration.
  taint {
    effect = "NoSchedule"
    key    = "velotime.app/node-pool"
    value  = "replay"
  }

  ssh_keys = var.ssh_keys

  lifecycle {
    ignore_changes       = [node_count]
    replace_triggered_by = [terraform_data.replay_node_plan]
  }
}

data "upcloud_kubernetes_cluster" "instance" {
  id = upcloud_kubernetes_cluster.instance.id
}

# With `hashicorp/local` Terraform provider one can output the kubeconfig to a file. The file can be easily
# used to configure `kubectl` or any other Kubernetes client.
resource "local_file" "kubeconfig" {
  count = var.store_kubeconfig ? 1 : 0

  content  = data.upcloud_kubernetes_cluster.instance.kubeconfig
  filename = "${path.module}/kubeconfig.yml"
}
