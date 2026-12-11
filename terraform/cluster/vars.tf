variable "basename" {
  default     = "velotime"
  description = "Basename to use when naming resources created by this configuration."
  type        = string
}

variable "zone" {
  description = "UpCloud zone for resource provisioning."
  type        = string
}

variable "plan" {
  default     = "dev-md"
  description = "UpCloud plan for the Kubernetes cluster control plane."
  type        = string
}

variable "node_groups" {
  default = {
    default = { plan = "CLOUDNATIVE-1xCPU-4GB", count = 3 }
  }
  description = "Fixed-size worker node groups, keyed by group name: UpCloud plan and node count for each."
  type = map(object({
    plan  = string
    count = number
  }))

  validation {
    condition     = length(var.node_groups) > 0
    error_message = "At least one worker node group is required."
  }

  validation {
    condition     = alltrue([for name, group in var.node_groups : group.count >= 1])
    error_message = "Each worker node group needs at least one node."
  }

  validation {
    condition     = !contains(keys(var.node_groups), "replay")
    error_message = "\"replay\" is reserved for the replay node group (replay_node_group)."
  }
}

variable "replay_node_plan" {
  default     = "CLOUDNATIVE-2xCPU-4GB"
  description = "UpCloud plan for the replay worker nodes."
  type        = string
}

variable "replay_node_group" {
  default     = false
  description = "Create the tainted replay node group, sized by the replay node sizer (production only)."
  type        = bool
}

variable "store_kubeconfig" {
  default     = true
  description = "If set to `true`, store kubeconfig as a file with `local_file` to module path."
  type        = bool
}

variable "gateway" {
  description = "Instance gateway id."
  type        = string
}

variable "network" {
  description = "Instance network id."
  type        = string
}

variable "ssh_keys" {
  description = "Authorized SSH public keys for cluster nodes."
  type        = list(string)
  sensitive   = true
}

variable "admin_ip_filter" {
  description = "IP addresses/CIDRs allowed to access the cluster control plane."
  type        = list(string)
  sensitive   = true
}
