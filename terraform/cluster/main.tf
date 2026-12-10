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

# Create a node group for your cluster
# Node group is a group of worker nodes that are created based on the same template
# You can have multiple node groups with different configurations in your cluster
resource "upcloud_kubernetes_node_group" "group" {
  name = "default"

  // All nodes in this group will be joined to this cluster
  cluster = upcloud_kubernetes_cluster.instance.id

  // Fixed size: nothing autoscales this group (owner, 2026-12-10). Change cluster_node_count in the
  // environment's tfvars to resize it.
  node_count = var.nodes

  // Plan for each node; you can check available plans with upcloud CLI tool (`upctl server plans`) or by making a call to API (https://developers.upcloud.com/1.3/7-plans/)
  plan = var.node_plan

  dynamic "cloud_native_plan" {
    for_each = startswith(var.node_plan, "CLOUDNATIVE") ? [1] : []

    content {
      storage_tier = "standard"
      storage_size = 20
    }
  }

  // With `anti_affinity` set to true, UKS will attempt to deploy nodes in this group to different compute hosts
  anti_affinity = true

  // Each node in this group will have the following labels
  labels = {
    managedBy = "terraform"
    project   = var.basename
  }

  // If uncommented, Eeach node in this group will have this taint
  # taint {
  #   effect = "NoExecute"
  #   key    = "key"
  #   value  = "value"
  # }

  // Each node in this group will have keys defined in this list configured as authorized keys (for "debian" user)
  ssh_keys = var.ssh_keys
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
    ignore_changes = [node_count]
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
