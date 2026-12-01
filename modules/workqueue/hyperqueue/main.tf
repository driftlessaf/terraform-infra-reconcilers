/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

terraform {
  required_version = ">= 1.9"

  required_providers {
    ko     = { source = "ko-build/ko" }
    cosign = { source = "chainguard-dev/cosign" }
    google = {
      source  = "hashicorp/google"
      version = ">= 8.7.0"
    }
  }
}

locals {
  # Floor division for all shards
  base_concurrency = floor(var.concurrent-work / var.shards)

  # Remainder distributed across first N shards (1 extra each)
  remainder = var.concurrent-work - (local.base_concurrency * var.shards)

  base_regional_concurrency = var.regional-concurrent-work != null ? floor(var.regional-concurrent-work / var.shards) : null
  regional_remainder        = var.regional-concurrent-work != null ? var.regional-concurrent-work - (local.base_regional_concurrency * var.shards) : null

  # Flatten (region, shard) pairs for authorize-private-service calls
  auth_pairs = flatten([
    for region in keys(var.regions) : [
      for shard in range(var.shards) : {
        key    = "${region}-${shard}"
        region = region
        shard  = tostring(shard)
      }
    ]
  ])
}

# Instantiate N workqueue modules
module "workqueue" {
  for_each = toset([for i in range(var.shards) : tostring(i)])

  source = "../"

  project_id = var.project_id
  name       = "${var.name}-${each.key}"
  regions    = var.regions

  reconciler-service = var.reconciler-service
  # First `remainder` shards get base+1, rest get base
  concurrent-work                  = tonumber(each.key) < local.remainder ? local.base_concurrency + 1 : local.base_concurrency
  regional-concurrent-work         = var.regional-concurrent-work != null ? (tonumber(each.key) < local.regional_remainder ? local.base_regional_concurrency + 1 : local.base_regional_concurrency) : null
  batch-size                       = var.batch-size
  max-retry                        = var.max-retry
  scheduled_wait_warning_threshold = var.scheduled_wait_warning_threshold
  backoff_floor                    = var.backoff_floor
  enable_dead_letter_alerting      = var.enable_dead_letter_alerting

  team                    = var.team
  product                 = var.product
  deletion_protection     = var.deletion_protection
  notification_channels   = var.notification_channels
  labels                  = var.labels
  multi_regional_location = var.multi_regional_location
  bucket_location         = var.bucket_location

  error_event_ingress = var.error_event_ingress

  resource_manager_tags = var.resource_manager_tags
  project_number        = var.project_number
}

# Service account for hyperqueue router
resource "google_service_account" "hyperqueue" {
  project    = var.project_id
  account_id = "${var.name}-hq"
}

# Authorize hyperqueue to call each workqueue's receiver
module "hyperqueue-calls-receiver" {
  for_each = { for pair in local.auth_pairs : pair.key => pair }

  source = "chainguard-dev/common/infra//modules/authorize-private-service"

  project_id = var.project_id
  region     = each.value.region
  name       = module.workqueue[each.value.shard].receiver.name

  service-account = google_service_account.hyperqueue.email
  version         = "1.106.2"
}

# Hyperqueue service using regional-go-service
module "hyperqueue-service" {
  source             = "chainguard-dev/common/infra//modules/regional-go-service"
  observability_role = var.observability_role
  project_id         = var.project_id
  name               = "${var.name}-hq"
  regions            = var.regions
  labels             = merge({ "service" : "workqueue-hyperqueue" }, var.labels)
  team               = var.team
  product            = var.product

  deletion_protection = var.deletion_protection
  service_account     = google_service_account.hyperqueue.email

  containers = {
    "hyperqueue" = {
      source = {
        working_dir = "${path.module}/../../.."
        importpath  = "chainguard.dev/terraform-infra-reconcilers/modules/workqueue/hyperqueue/cmd/hyperqueue"
      }
      ports = [{ container_port = 8080 }]
      regional-env = [
        {
          name = "SHARD_URLS"
          value = {
            for region in keys(var.regions) : region => join(",", [
              for shard in range(var.shards) : module.hyperqueue-calls-receiver["${region}-${shard}"].uri
            ])
          }
        },
      ]
    }
  }

  notification_channels = var.notification_channels

  resource_manager_tags = var.resource_manager_tags
  project_number        = var.project_number
  version               = "1.106.2"
}
