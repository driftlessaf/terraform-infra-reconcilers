/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

variable "project_id" {
  type        = string
  description = "The GCP project ID"
}

variable "name" {
  type        = string
  description = "Name for the reconciler service"
}

variable "regions" {
  description = "A map from region names to a network and subnetwork."
  type = map(object({
    network = string
    subnet  = string
  }))
}

variable "primary-region" {
  type        = string
  description = "Primary region for the service"
}

variable "service_account" {
  type        = string
  description = "Service account email to run the reconciler"
}

variable "broker" {
  description = "A map from region names to the Pub/Sub topic used as a CloudEvents broker"
  type        = map(string)
}

variable "extra_brokers" {
  description = "Additional broker topics keyed by ce-type then region, such as entries from the cloudevent-broker `dedicated` output. The PR-event subscription gets a parallel subscription on that topic for each listed type it consumes, alongside the shared-broker one. Forwarded to cloudevents-workqueue."
  type        = map(map(string))
  default     = {}
}

variable "fan_in_region" {
  description = "Optional serving region for events from broker regions without a local subscriber. Null subscribes only in serving regions. Cross-project topics require the deployer to have pubsub.topics.attachSubscription."
  type        = string
  default     = null
}

variable "paused" {
  description = "Removes issue/PR intake services, subscriptions and their Pub/Sub backlogs and dead letters, and stops automatic dispatch. Drain or export intake before pausing. Unpausing does not replay discarded or missed events; use a fresh event or explicit enqueue. Workqueue keys remain, and already-running reconciles can finish. Set false explicitly to resume dispatch unless dispatch_paused is true. When dispatch_paused is null, removing paused restores null and can leave the scheduler paused. Null retains intake; dispatch_paused controls scheduling when set."
  type        = bool
  default     = null
}

variable "dispatch_paused" {
  description = "Pauses automatic dispatch and dead-letter reenqueue while retaining intake. Null follows paused for compatibility. A full pause always stops dispatch. Already-running reconciles and manual invocations can continue."
  type        = bool
  default     = null
}

variable "drop_shared_types" {
  description = "ce-types whose shared-broker PR-event subscriptions to remove once the broker ingress routes them to their extra_brokers topics. Only subscriptions filtered on exactly that type are removed. Forwarded to cloudevents-workqueue."
  type        = set(string)
  default     = []
}

variable "error_event_ingress" {
  description = "Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable."
  type = object({
    name = string
  })
  default = null
}

variable "trace_event_ingress" {
  description = "Optional CloudEvents broker for agent-trace emission, forwarded to the underlying reconciler. When set, the reconciler is authorized to publish to the named broker and EVENT_INGRESS_URI is populated on the reconciler containers. Set to null to disable."
  type = object({
    name = string
  })
  default = null
}

variable "filters" {
  description = "CloudEvents filters for selecting events to process (applied to both issue and PR events)"
  type        = list(map(string))
  default     = []
}

variable "containers" {
  description = "The containers to run in the service."
  type = map(object({
    source = object({
      base_image  = optional(string, "cgr.dev/chainguard/git:latest@sha256:3f0d26b94f771fa99a083105ebad14e2386e7860e68d13e5e70ae1fb42629e25")
      working_dir = string
      importpath  = string
      env         = optional(list(string), [])
    })
    args = optional(list(string), [])
    ports = optional(list(object({
      name           = optional(string, "h2c")
      container_port = number
    })), [])
    resources = optional(
      object(
        {
          limits = optional(object(
            {
              cpu    = string
              memory = string
            }
          ), null)
          cpu_idle          = optional(bool)
          startup_cpu_boost = optional(bool, true)
        }
      ),
      {}
    )
    env = optional(list(object({
      name  = string
      value = optional(string)
      value_source = optional(object({
        secret_key_ref = object({
          secret  = string
          version = string
        })
      }), null)
    })), [])
    regional-env = optional(list(object({
      name  = string
      value = map(string)
    })), [])
    regional-cpu-idle = optional(map(bool), {})
    volume_mounts = optional(list(object({
      name       = string
      mount_path = string
    })), [])
    startup_probe = optional(object({
      initial_delay_seconds = optional(number)
      timeout_seconds       = optional(number, 240)
      period_seconds        = optional(number, 240)
      failure_threshold     = optional(number, 1)
      tcp_socket = optional(object({
        port = optional(number)
      }), null)
      grpc = optional(object({
        port    = optional(number)
        service = optional(string)
      }), null)
    }), null)
    liveness_probe = optional(object({
      initial_delay_seconds = optional(number)
      timeout_seconds       = optional(number)
      period_seconds        = optional(number)
      failure_threshold     = optional(number)
      http_get = optional(object({
        path = optional(string)
        http_headers = optional(list(object({
          name  = string
          value = string
        })), [])
      }), null)
      grpc = optional(object({
        port    = optional(number)
        service = optional(string)
      }), null)
    }), null)
  }))
}

variable "concurrent-work" {
  description = "The amount of concurrent work to dispatch at a given time."
  type        = number
  default     = 1
}

variable "mode" {
  description = "Reconciler mode: short runs Cloud Run services; long runs a Cloud Run Job per dispatch tick."
  type        = string
  default     = "short"
  validation {
    condition     = contains(["short", "long"], var.mode)
    error_message = "mode must be short or long"
  }
}

variable "max-retry" {
  description = "The maximum number of times a task will be retried."
  type        = number
  default     = 3
}

variable "claim_window" {
  description = "Long mode only: how long after it starts a job execution keeps claiming keys into its free slots (every claim_poll, while it still has work in flight) instead of claiming once at startup. \"0s\" keeps the single pass at startup. Leave room within job_timeout for a key claimed at the end of the window to finish."
  type        = string
  default     = "0s"
}

variable "dead_letter_alert_threshold" {
  description = "Number of dead-lettered keys above which the alert fires."
  type        = number
  default     = 1
}

variable "dead_letter_alert_duration" {
  description = "How long the dead-lettered keys count must stay above the threshold before the alert fires (e.g. '0s', '600s')."
  type        = string
  default     = "0s"
}

variable "egress" {
  type        = string
  description = "Which type of egress traffic to send through the VPC."
  default     = "PRIVATE_RANGES_ONLY"
}

variable "issue_priority" {
  description = "Priority for issue events in the workqueue"
  type        = number
  default     = 50
}

variable "pr_priority" {
  description = "Priority for PR events in the workqueue"
  type        = number
  default     = 200
}

variable "octo_sts_identity" {
  description = <<EOD
The reconciler's octo-sts identity (the same value passed to the binary as
OCTO_IDENTITY). Used only to scope PR events when own_prs_only is set, since
changemanager names this reconciler's branches "<octo_sts_identity>/...".
Filter-only here: unlike github-metapathreconciler this module wires no auth to
it (the binary handles GitHub auth itself).
EOD
  type        = string
  default     = ""
  validation {
    condition     = !var.own_prs_only || var.octo_sts_identity != ""
    error_message = "octo_sts_identity must be set when own_prs_only is true."
  }
}

variable "own_prs_only" {
  description = <<EOD
Scope the PR-event subscription to PRs this reconciler authored — those on
branches named "<octo_sts_identity>/...". Never affects the issues subscription
(issue events carry no headbranch).

Defaults true, since most reconcilers only act on their own PRs. Set false for
reconcilers that act on PRs they did NOT author, since scoping to own branches
would hide those PRs.
EOD
  type        = bool
  default     = true
}

variable "dashboard_labels" {
  description = "Additional labels for the dashboard"
  type        = map(string)
  default     = {}
}

variable "dashboard_alerts" {
  description = "Alert configurations for the dashboard"
  type        = any
  default     = {}
}

variable "dashboard_service_sections" {
  description = "Service-specific dashboard sections (outputs of dashboard/sections/* modules) appended to this reconciler's dashboard. A reconciler whose own metrics answer a question the generic sections cannot renders them here rather than in a second dashboard nobody opens."
  type        = list(any)
  default     = []
}

variable "notification_channels" {
  type        = list(string)
  description = "Notification channels for alerts"
  default     = []
}

variable "deletion_protection" {
  type        = bool
  description = "Protect the reconciler and workqueue from deletion. Intake subscriber services are unprotected so paused can remove them; drain or export their Pub/Sub backlogs and dead letters before pausing."
  default     = true
}

variable "request_timeout_seconds" {
  description = "The request timeout for the service in seconds."
  type        = number
  default     = 300
}

variable "batch-size" {
  description = "Optional limit on work launched by each dispatcher pass. In long mode this caps concurrent reconciles in one Job execution without lowering concurrent-work across executions. Null keeps the regional default."
  type        = number
  default     = null

  validation {
    condition     = var.batch-size == null ? true : var.batch-size >= 1 && var.batch-size <= var.concurrent-work && floor(var.batch-size) == var.batch-size
    error_message = "batch-size must be a positive integer no greater than concurrent-work."
  }
}

variable "scaling" {
  description = "Scaling configuration for the reconciler service, forwarded to regional-go-reconciler. max_instance_request_concurrency bounds how many reconciles share one instance; set it to 1 for per-key work (clones, builds, agents) too heavy to share. Applies in short mode only: a long-mode reconciler is a Cloud Run Job and has no service to scale."
  type = object({
    min_instances                    = optional(number, 0)
    max_instances                    = optional(number, 100)
    service_max_instances            = optional(number)
    max_instance_request_concurrency = optional(number, 1000)
  })
  default = {}
}

variable "team" {
  type        = string
  description = "Team label for the service"
}

variable "product" {
  type        = string
  description = "Product label for the service"
}

variable "launch_stage" {
  description = "The launch stage of the Cloud Run service (e.g. BETA to leverage features like disk volumes)."
  type        = string
  default     = "GA"
}

variable "dlq_operators" {
  description = "IAM members granted roles/storage.objectAdmin on the workqueue bucket for dead-letter queue operations (inspect, drain, purge). Format: \"user:email\" or \"serviceAccount:email\"."
  type        = list(string)
  default     = []
}

variable "microvm" {
  description = "Add the microvm dashboard sections (control-plane + agent-pod metrics). The agent-pod section is scoped to the reconciler's octo-sts identity, which by convention equals the GKE namespace its microvm agents run in. Requires octo_sts_identity to be set."
  type        = bool
  default     = false
  validation {
    condition     = !var.microvm || var.octo_sts_identity != ""
    error_message = "octo_sts_identity must be set when microvm is true (the agent namespace matches it)."
  }
}
variable "observability_role" {
  type        = string
  default     = null
  description = "Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit."

  validation {
    condition     = var.observability_role == null || can(regex("^(projects|organizations)/[^/]+/roles/[^/]+$", var.observability_role))
    error_message = "observability_role must be a fully-qualified role id: projects/{project}/roles/{role_id} or organizations/{org}/roles/{role_id}."
  }
}

variable "resource_manager_tags" {
  description = "Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>."
  type        = map(string)
  default     = {}
  nullable    = false

  validation {
    condition = alltrue([
      for key, value in var.resource_manager_tags :
      can(regex("^tagKeys/[0-9]+$", key)) && can(regex("^tagValues/[0-9]+$", value))
    ])
    error_message = "resource_manager_tags keys must be tagKeys/<numeric-id> and values must be tagValues/<numeric-id>."
  }
}

variable "dispatch_control" {
  description = "Optional schema-1 GCS runtime control for dispatcher passes and dead-letter reenqueue. The module grants dedicated dispatcher and reenqueue identities objectViewer on the control bucket; the caller grants its existing shared dispatcher identity the same read-only access. Null leaves existing behavior unchanged. Shadow observes without holding; enforce refuses off, missing or unreadable records."
  type = object({
    bucket = string
    name   = string
    mode   = optional(string, "enforce")
  })
  default = null
  validation {
    condition     = var.dispatch_control == null ? true : (var.dispatch_control.bucket != "" && var.dispatch_control.name != "" && contains(["shadow", "enforce"], var.dispatch_control.mode))
    error_message = "dispatch_control requires a bucket, name and shadow or enforce mode."
  }
}
