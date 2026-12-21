/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

variable "project_id" {
  description = "The GCP project ID"
  type        = string
}

variable "name" {
  description = "The name of the reconciler (base name without suffixes)"
  type        = string
}

variable "service_name" {
  description = "The name of the reconciler service (defaults to name-rec)"
  type        = string
  default     = ""
}

variable "workqueue_name" {
  description = "The name of the workqueue (defaults to name-wq)"
  type        = string
  default     = ""
}

// Workqueue configuration
variable "max_retry" {
  description = "The maximum number of retry attempts for workqueue tasks"
  type        = number
  default     = 20
}

variable "concurrent_work" {
  description = "The amount of concurrent work the workqueue dispatches"
  type        = number
  default     = 20
}

variable "shards" {
  description = "Number of workqueue shards. When > 1, dashboard shows per-shard metrics."
  type        = number
  default     = 1
}

variable "workqueue_latency_titles" {
  description = "Optional titles for the workqueue processing and scheduled-wait latency charts."
  type = object({
    process = optional(string, "Work processing latency (p99)")
    wait    = optional(string, "Work wait times (p99 by priority)")
  })
  default = {}
}

// Section visibility
variable "workqueue_time_to_drain" {
  description = "Add a workqueue chart estimating the hours until the queued backlog drains, by priority class. Off by default: a dashboard already at Cloud Monitoring's 50-widget limit cannot take another tile."
  type        = bool
  default     = false
}

variable "sections" {
  description = "Configure visibility of optional dashboard sections"
  type = object({
    github = optional(bool, false)
    agents = optional(bool, false)
    // microvm, unlike the others, is a namespace string rather than a bool:
    // set it to the GKE namespace this reconciler's microvm agent pods run in
    // to add the control-plane (scoped by service_name) and agent-pod (scoped
    // to that namespace) sections. The empty string adds the control-plane
    // section alone, for a reconciler whose guests run on shared node pods
    // that no namespace of its own holds. Null omits both.
    microvm = optional(string, null)
  })
  default = {}
}

// An alert chart references a policy, it does not create one: the caller owns
// the google_monitoring_alert_policy, and the description and troubleshooting
// steps its documentation has to carry. The map key titles the chart.
//
// Same shape as the sibling dashboard/service and dashboard/workqueue modules.
variable "alerts" {
  description = "A mapping from alerting policy names to the alert ids to add to the dashboard"
  type        = map(string)
  default     = {}
}

variable "notification_channels" {
  description = "List of notification channels for alerts"
  type        = list(string)
  default     = []
}

variable "mode" {
  description = "Reconciler mode: \"short\" (Cloud Run Service) or \"long\" (Cloud Run Job per cron tick)"
  type        = string
  default     = "short"
  validation {
    condition     = contains(["short", "long"], var.mode)
    error_message = "mode must be \"short\" or \"long\""
  }
}

variable "labels" {
  description = "Additional labels to add to the dashboard"
  type        = map(string)
  default     = {}
}

variable "service_sections" {
  description = "Service-specific dashboard sections (outputs of dashboard/sections/* modules) appended to the layout before the resources section"
  type        = list(any)
  default     = []
}

variable "service_sections_first" {
  description = "Place service-specific sections before the generic workqueue and reconciler sections."
  type        = bool
  default     = false
}
