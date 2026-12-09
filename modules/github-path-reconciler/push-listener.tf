/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

module "push-listener" {
  source             = "chainguard-dev/common/infra//modules/regional-go-service"
  observability_role = var.observability_role

  name       = "${var.name}-push"
  project_id = var.project_id
  regions    = var.regions

  service_account = var.service_account

  containers = {
    push-listener = {
      source = {
        working_dir = path.module
        importpath  = "./cmd/push"
      }
      ports = [{
        container_port = 8080
      }]
      env = concat([{
        name  = "PROJECT_ID"
        value = var.project_id
        }, {
        name  = "REPOS_CONFIG"
        value = jsonencode(var.repos)
        }, {
        name  = "OCTO_IDENTITY"
        value = var.octo_sts_identity
        }],
        local.push_listener_trace_environment,
        var.github_app_id != 0 ? [{
          name  = "GITHUB_APP_ID"
          value = tostring(var.github_app_id)
          }, {
          name  = "GITHUB_APP_KEY"
          value = var.github_app_key
        }] : []
      )
      regional-env = [{
        name  = "WORKQUEUE_ADDR"
        value = { for region, auth in module.authorize-receiver-per-region : region => auth.uri }
      }]
    }
  }

  egress = "PRIVATE_RANGES_ONLY"

  deletion_protection   = var.deletion_protection
  notification_channels = var.notification_channels
  labels                = var.labels
  product               = var.product
  team                  = var.team
  resource_manager_tags = var.resource_manager_tags
  version               = "1.117.1"
}

locals {
  push_listener_trace_environment = var.push_listener_trace_sampling_rate == null ? [] : [{
    name  = "OTEL_TRACE_SAMPLING_RATE"
    value = tostring(var.push_listener_trace_sampling_rate)
  }]

  # Preserve local delivery where a listener exists; fan in only remote topics.
  push_broker_regions = var.fan_in_region == null ? toset(keys(var.regions)) : setunion(keys(var.regions), keys(var.broker))
  push_target_regions = {
    for region in local.push_broker_regions :
    region => contains(keys(var.regions), region) ? region : var.fan_in_region
  }

  # Subscription map for push triggers.
  #
  # When var.repos is non-empty, create one trigger per (repo, region) pair
  # with a subject filter scoped to "owner/repo".
  #
  # When var.repos is empty (GitHub App installation mode — repos are
  # determined by where the app is installed), create one trigger per region
  # with no subject filter, so all pushes for every repo the app receives
  # webhooks for reach the handler. The handler discovers per-repo config by
  # fetching .{identity}.yaml at the pushed SHA. This mirrors the pattern in
  # cloudevents-prs in the github-metapathreconciler module.
  push_subscriptions = var.paused || !var.enable_push_listener ? {} : (
    length(var.repos) > 0 ? {
      for pair in setproduct(keys(local.push_target_regions), var.repos) :
      "${pair[1].owner}/${pair[1].repo}/${pair[0]}" => {
        region  = pair[0]
        target  = local.push_target_regions[pair[0]]
        subject = "${pair[1].owner}/${pair[1].repo}"
      }
      } : {
      for region, target in local.push_target_regions :
      region => {
        region  = region
        target  = target
        subject = null
      }
    }
  )
}

# Subscribe to push events. Shape depends on whether var.repos is set; see
# local.push_subscriptions above.
module "push-subscription" {
  for_each = local.push_subscriptions

  source = "chainguard-dev/common/infra//modules/cloudevent-trigger"

  name   = "${var.name}-push"
  broker = var.broker[each.value.region]
  filter = each.value.subject == null ? {
    type = "dev.chainguard.github.push"
    } : {
    type    = "dev.chainguard.github.push"
    subject = each.value.subject
  }

  private-service = {
    region = each.value.target
    name   = module.push-listener.names[each.value.target]
  }

  project_id = var.project_id

  product = var.product
  team    = var.team

  notification_channels = var.notification_channels
  resource_manager_tags = var.resource_manager_tags

  version = "1.117.1"
}
