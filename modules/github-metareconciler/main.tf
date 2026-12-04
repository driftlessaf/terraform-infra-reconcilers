terraform {
  required_version = ">= 1.9"
}

/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

terraform {
  required_providers {
    ko     = { source = "ko-build/ko" }
    cosign = { source = "chainguard-dev/cosign" }
    # Declare transitive providers so test mocks attach at this module's root.
    google      = { source = "hashicorp/google" }
    google-beta = { source = "hashicorp/google-beta" }
    random      = { source = "hashicorp/random" }
  }
}

locals {
  # PR event types this reconciler consumes. check_run/check_suite scoped to
  # "completed" — non-terminal check events only cause wasted reconciles.
  pr_event_types = [
    { type = "dev.chainguard.github.pull_request" },
    { type = "dev.chainguard.github.pull_request_review" },
    { type = "dev.chainguard.github.pull_request_review_comment" },
    { type = "dev.chainguard.github.check_run", action = "completed" },
    { type = "dev.chainguard.github.check_suite", action = "completed" },
  ]
}

# Regional Go reconciler for processing GitHub issues and PRs
module "reconciler" {
  source             = "../regional-go-reconciler"
  observability_role = var.observability_role

  project_id      = var.project_id
  name            = var.name
  regions         = var.regions
  primary-region  = var.primary-region
  service_account = var.service_account
  team            = var.team
  product         = var.product
  egress          = var.egress

  # Workqueue configuration
  dispatch_control = var.dispatch_control
  mode             = var.mode
  paused           = var.paused == true ? true : (var.dispatch_paused == null ? var.paused : var.dispatch_paused)
  concurrent-work  = var.concurrent-work
  batch-size       = var.batch-size
  max-retry        = var.max-retry
  claim_window     = var.claim_window

  scaling = var.scaling

  # Dead-letter alerting configuration
  dead_letter_alert_threshold = var.dead_letter_alert_threshold
  dead_letter_alert_duration  = var.dead_letter_alert_duration

  # Container configuration
  containers = var.containers

  request_timeout_seconds = var.request_timeout_seconds
  launch_stage            = var.launch_stage

  notification_channels = var.notification_channels
  deletion_protection   = var.deletion_protection
  error_event_ingress   = var.error_event_ingress
  trace_event_ingress   = var.trace_event_ingress
  dlq_operators         = var.dlq_operators
  resource_manager_tags = var.resource_manager_tags

}

# CloudEvents to Workqueue bridge for issue events
module "cloudevents-issues" {
  count              = var.paused == true ? 0 : 1
  source             = "../cloudevents-workqueue"
  observability_role = var.observability_role

  project_id = var.project_id
  name       = "${var.name}-ce"
  regions    = var.regions

  broker        = var.broker
  fan_in_region = var.fan_in_region
  filters       = var.filters

  # Use issue URL as the workqueue key
  extension_key = "issueurl"

  # Send to the reconciler's workqueue
  workqueue = module.reconciler.receiver

  priority = var.issue_priority

  notification_channels = var.notification_channels
  # Pausing removes intake subscriptions; protect the workqueue independently.
  deletion_protection = false

  team    = var.team
  product = var.product

  resource_manager_tags = var.resource_manager_tags
}

# CloudEvents to Workqueue bridge for pull request events
module "cloudevents-prs" {
  count              = var.paused == true ? 0 : 1
  source             = "../cloudevents-workqueue"
  observability_role = var.observability_role

  project_id = var.project_id
  name       = "${var.name}-pr"
  regions    = var.regions

  broker            = var.broker
  fan_in_region     = var.fan_in_region
  extra_brokers     = var.extra_brokers
  drop_shared_types = var.drop_shared_types
  # One trigger per (subject × type); the issues subscription keeps the unscoped
  # var.filters. The pullrequesturl attribute requirement still excludes branch CI.
  filters = flatten([
    for f in var.filters : [
      for t in local.pr_event_types : merge(f, t)
    ]
  ])

  # When own_prs_only is set, deliver only PR events for branches this reconciler
  # authored (changemanager names them "<octo_sts_identity>/..."). Applied to PR
  # events only — the cloudevents-issues subscription above must not get a
  # headbranch filter, since issue events carry no headbranch attribute.
  filter_prefix = var.own_prs_only ? { headbranch = "${var.octo_sts_identity}/" } : {}

  # Use pull request URL as the workqueue key
  extension_key = "pullrequesturl"

  # Send to the reconciler's workqueue
  workqueue = module.reconciler.receiver

  priority = var.pr_priority

  notification_channels = var.notification_channels
  deletion_protection   = false

  team    = var.team
  product = var.product

  resource_manager_tags = var.resource_manager_tags
}

moved {
  from = module.cloudevents-issues
  to   = module.cloudevents-issues[0]
}

moved {
  from = module.cloudevents-prs
  to   = module.cloudevents-prs[0]
}

# Dashboard for monitoring the reconciler
module "dashboard" {
  source = "../dashboard/reconciler"

  project_id      = var.project_id
  name            = var.name
  max_retry       = var.max-retry
  concurrent_work = var.concurrent-work
  mode            = var.mode

  sections = {
    github  = true
    agents  = true
    microvm = var.microvm ? var.octo_sts_identity : null
  }

  labels = merge({
    (var.name) : ""
    "github" : ""
  }, var.dashboard_labels)

  service_sections = var.dashboard_service_sections

  alerts                = var.dashboard_alerts
  notification_channels = var.notification_channels
}
