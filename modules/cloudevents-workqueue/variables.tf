variable "project_id" {
  description = "The GCP project ID"
  type        = string
}

variable "subscriber_source" {
  description = "Optional replacement Go command for the subscriber service, with a working directory and import path."
  type = object({
    working_dir = string
    importpath  = string
  })
  default = null
}

variable "scaling" {
  description = "Scaling of the subscriber service, passed to regional-go-service. Bound max_instances (and service_max_instances, which bounds every revision receiving traffic combined) when a replacement subscriber holds per-instance resources such as database connections."
  type = object({
    min_instances                    = optional(number, 0)
    max_instances                    = optional(number, 100)
    service_max_instances            = optional(number)
    max_instance_request_concurrency = optional(number)
  })
  default = {}
}

variable "cpu_idle" {
  description = "A map of region names to cpu_idle settings for the subscriber service. When true, the default, Cloud Run allocates CPU only while a request is served (request-based billing). Set false for a region when a replacement subscriber works between requests, such as refreshing state in the background; Cloud Run then bills each instance there for its whole lifetime."
  type        = map(bool)
  default     = {}
  nullable    = false
}

variable "enable_observability_iam" {
  description = "Whether the module grants the subscriber's service account the observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent, or observability_role) on the project. Set false when service_account names an account whose grants the caller manages itself, such as one shared with other services, where per-service grants would create overlapping non-authoritative IAM members that revoke each other on destroy."
  type        = bool
  default     = true
  nullable    = false
}

variable "service_account" {
  description = <<EOD
A service account to run the subscriber service as, given by its email. The
module then creates no account of its own, and grants this one permission to
call the workqueue and, unless enable_observability_iam is false, the
observability roles. Leave unset to have the module create one.

The email is wrapped in an object so that whether it is set is known at plan
even when the email is not, as for an account created in the same apply:

  service_account = { email = google_service_account.mirror.email }

Setting it on an existing instance destroys the account the module created.
Grants other configuration builds from the subscriber_service_account output
move to the given account; grants that name the old email directly are left
pointing at a deleted account.
EOD
  type = object({
    email = string
  })
  default = null

  validation {
    condition     = var.service_account == null || try(length(var.service_account.email) > 0, false)
    error_message = "service_account.email must be a non-empty email."
  }
}

variable "subscriber_extra_env" {
  description = "Additional environment variables for a replacement subscriber command."
  type = list(object({
    name  = string
    value = string
  }))
  default = []
}

variable "name" {
  description = "The base name for resources"
  type        = string
}

variable "regions" {
  description = "A map of regions to launch services in (see regional-go-service module for format)"
  type = map(object({
    network = string
    subnet  = string
  }))
}

variable "broker" {
  type        = map(string)
  description = "A map from each of the input region names to the name of the Broker topic in that region."
}

variable "extra_brokers" {
  description = <<EOD
Additional broker topics, keyed by ce-type then region, such as entries from
the cloudevent-broker `dedicated` output. Each trigger whose type clauses can
match a listed type (its filter `type` is that type or unset, any `type` prefix
matches it, and `filter_not` does not exclude it) gets a parallel trigger on
that type's topic in its region, with the same filter clauses and subscriber. The shared-broker triggers stay, so delivery continues on
whichever topic the broker ingress publishes the type to. Each parallel
subscription is billed for its topic's full volume, so list only types this
subscriber consumes. Regions not in `regions` are ignored unless
`fan_in_region` is set.

  extra_brokers = {
    "dev.chainguard.github.check_run" = {
      "us-east4" = "enforce-prod-ingress-dev-chainguard-github-check_run-us-east4"
    }
  }
EOD
  type        = map(map(string))
  default     = {}
}

variable "fan_in_region" {
  description = <<EOD
A region in `regions` whose subscriber receives the events published in
`broker` and `extra_brokers` regions that are not in `regions`. By default
those regions get no triggers, and events published there never reach this
subscriber. Set it when the subscriber runs in fewer regions than the broker
publishes to, for example a single-region project reading a three-region
broker in another project:

  regions       = { "us-central1" = { ... } }
  fan_in_region = "us-central1"
  broker = {
    for r in ["us-central1", "us-east4", "us-west1"] :
    r => "projects/<broker-project>/topics/<broker>-$${r}"
  }

A broker in another project must grant this project's deployer
`pubsub.topics.attachSubscription` on each topic. The added triggers are named
by their broker region, so setting this input only adds triggers and leaves
every existing trigger as it is.
EOD
  type        = string
  default     = null

  validation {
    condition     = var.fan_in_region == null || contains(keys(var.regions), coalesce(var.fan_in_region, "-"))
    error_message = "fan_in_region must be a key of regions."
  }
}

variable "drop_shared_types" {
  description = <<EOD
ce-types whose shared-broker triggers to remove once the broker ingress routes
them to dedicated topics, where the `extra_brokers` triggers receive them. Only
a trigger whose filter `type` equals a listed type is removed; untyped and
prefix-matched triggers keep their shared subscription, and every other trigger
keeps its address and name. Each removed trigger's region must have that type's
topic in `extra_brokers`.

Removing a trigger destroys its shared push subscription and its dead-letter
topic and subscription, discarding anything still in backlog or dead letters.
Cut over in separate applies:
1. Set `extra_brokers` and apply, so the dedicated triggers exist.
2. Route the type to its dedicated topics at the broker ingress and apply.
3. Wait until the shared subscription's backlog and dead letters are empty.
4. Set `drop_shared_types` and apply.
Reverse the order to roll back: clear `drop_shared_types` and apply before
routing the type back to the shared topic. Callers should gate this input on
the broker's cleanup state (for example a prereqs output listing types whose
route and drop_shared are both set) so it cannot apply before step 3.
EOD
  type        = set(string)
  default     = []

  validation {
    condition     = !contains(var.drop_shared_types, "")
    error_message = "drop_shared_types entries must be non-empty ce-types."
  }
}

variable "filters" {
  description = <<EOD
A list of Knative Trigger-style filters over cloud event attributes.

Each filter is a map of attribute key-value pairs that must match exactly.
Multiple filters are combined with OR logic (any filter can match).

Examples:
  # Single event type
  filters = [
    { "type" = "dev.chainguard.github.pull_request" }
  ]

  # Multiple event types
  filters = [
    { "type" = "dev.chainguard.github.pull_request" },
    { "type" = "dev.chainguard.github.pull_request_review" }
  ]

  # Filter by type and action
  filters = [
    {
      "type"   = "dev.chainguard.github.pull_request"
      "action" = "opened"
    }
  ]
EOD
  type        = list(map(string))
  default     = []
}

variable "filter_prefix" {
  description = <<EOD
Knative Trigger-style prefix clauses AND-composed with each per-trigger
positive filter from `filters`. Each entry produces a
`hasPrefix(attributes.ce-<key>, "<value>")` clause. For example, to
receive only PRs on branches a reconciler owns (its PR branches are named
"<identity>/..."):

  filter_prefix = { headbranch = "my-reconciler/" }
EOD
  type        = map(string)
  default     = {}
}

variable "filter_prefixes" {
  description = <<EOD
Alternative to `filter_prefix` for matching any one of several prefix sets.
A Pub/Sub filter AND-composes its clauses, so prefixes that should match as
an OR cannot share a trigger; each entry here gets its own trigger per
positive filter from `filters`. Use this to serve more than one branch
namespace from a single reconciler:

  filter_prefixes = [
    { headbranch = "my-reconciler/" },
    { headbranch = "other-reconciler/" },
  ]

Mutually exclusive with `filter_prefix`.
EOD
  type        = list(map(string))
  default     = []

  validation {
    condition     = length(var.filter_prefixes) == 0 || length(var.filter_prefix) == 0
    error_message = "Set filter_prefix or filter_prefixes, not both."
  }
}

variable "filter_not" {
  description = <<EOD
Negative-equality clauses AND-composed with each per-trigger positive
filter from `filters` (i.e. layered on top of every trigger this module
creates, not a separate trigger of their own). Each entry produces a
`NOT attributes.ce-<key>="<value>"` clause. Use a list (not a map) so
the same key can appear multiple times — e.g. to skip events from
several authors:

  filter_not = [
    { key = "authorid", value = "user-uuid-1" },
    { key = "authorid", value = "user-uuid-2" },
  ]
EOD
  type = list(object({
    key   = string
    value = string
  }))
  default = []
}

variable "extension_key" {
  description = "The CloudEvent extension attribute to use as the workqueue key (e.g., pullrequesturl or issueurl)"
  type        = string
}

variable "workqueue" {
  description = "The workqueue to send events to"
  type = object({
    name = string
  })
}

variable "notification_channels" {
  description = "List of notification channels for alerts"
  type        = list(string)
}

variable "alert_on_dead_letter" {
  description = "Create each trigger's dead-letter alert, which fires through notification_channels on the first event its subscription dead-letters after max_delivery_attempts. That covers events the subscriber rejected and events Pub/Sub could not deliver, such as while the subscriber was unreachable."
  type        = bool
  default     = false
  nullable    = false
}

variable "dead_letter_alert_documentation" {
  description = "Markdown attached to every trigger's dead-letter alert when alert_on_dead_letter is set. Empty attaches none."
  type        = string
  default     = ""
  nullable    = false
}



variable "team" {
  description = "Team label to apply to resources (replaces deprecated 'squad')."
  type        = string
}

variable "max_delivery_attempts" {
  description = "The maximum number of delivery attempts for any event."
  type        = number
  default     = 20
}

variable "minimum_backoff" {
  description = "The minimum delay between consecutive deliveries of a given message."
  type        = number
  default     = 10
}

variable "maximum_backoff" {
  description = "The maximum delay between consecutive deliveries of a given message."
  type        = number
  default     = 600
}

variable "ack_deadline_seconds" {
  description = "The deadline for acking a message."
  type        = number
  default     = 300
}

variable "product" {
  description = "Product label to apply to the service."
  type        = string
  default     = "unknown"
}

variable "deletion_protection" {
  description = "Whether to enable deletion protection for resources"
  type        = bool
  default     = true
}

variable "priority" {
  description = "Priority for workqueue items (higher values = higher priority)"
  type        = number
  default     = 0
}

variable "delay_seconds" {
  description = "Minimum delay (in seconds) before an enqueued key becomes eligible for processing, so bursts of events for the same key coalesce into ~one reconcile per window. 0 disables it."
  type        = number
  default     = 0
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

variable "project_number" {
  description = <<EOD
Optional project number of project_id, used to build tag binding parents. When
set, the module does not read the google_project data source. Pass it when a
caller uses a module-level depends_on, which would otherwise defer the data
source to apply and force every tag binding to be replaced. Must be known at
plan time (for example the number of an existing project read from a
`google_project` data source with no `depends_on`); leave it unset when the
project is created in the same apply.
EOD
  type        = string
  default     = null

  validation {
    condition     = var.project_number == null || can(regex("^[0-9]+$", var.project_number))
    error_message = "project_number must contain only digits."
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
