# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

mock_provider "ko" {}
mock_provider "cosign" {}
mock_provider "google" {
  mock_data "google_project" {
    defaults = {
      number = "123456789"
    }
  }
}
mock_provider "google-beta" {}
mock_provider "null" {}
mock_provider "random" {
  mock_resource "random_string" {
    override_during = plan
    defaults = {
      result = "abc123"
    }
  }
}

variables {
  project_id = "fixture-project"
  name       = "fixture"
  regions = {
    "us-central1" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-central1/subnetworks/fixture"
    }
  }
  concurrent-work = 2
  reconciler-service = {
    name = "fixture-reconciler"
  }
  team                  = "fixture"
  notification_channels = []
}

run "backoff_floor_is_off_by_default" {
  command = plan

  providers = {
    ko          = ko
    cosign      = cosign
    google      = google
    google-beta = google-beta
    null        = null
    random      = random
  }

  assert {
    condition = alltrue([
      for queue in values(module.workqueue) : queue.backoff_floor == false
    ])
    error_message = "with the option off no shard may keep a failed key's backoff"
  }
}

run "backoff_floor_is_forwarded" {
  command = plan

  providers = {
    ko          = ko
    cosign      = cosign
    google      = google
    google-beta = google-beta
    null        = null
    random      = random
  }

  variables {
    backoff_floor = true
  }

  assert {
    condition = alltrue([
      for queue in values(module.workqueue) : queue.backoff_floor == true
    ])
    error_message = "the configured backoff floor was not forwarded to every shard"
  }
}
