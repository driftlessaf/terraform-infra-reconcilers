# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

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
  concurrent-work = 1
  reconciler-service = {
    name = "fixture-reconciler"
  }
  team                  = "fixture"
  notification_channels = []
}

run "backoff_floor_is_absent_by_default" {
  command = plan

  assert {
    condition     = length([for e in local.short_mode_dispatcher_env : e if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == 0
    error_message = "with the option off the short-mode dispatcher environment must not name the backoff floor, so an existing queue is not redeployed"
  }
}

run "backoff_floor_is_forwarded" {
  command = plan

  variables {
    backoff_floor = true
  }

  assert {
    condition     = one([for e in local.short_mode_dispatcher_env : e.value if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == "true"
    error_message = "the configured backoff floor was not forwarded to the short-mode dispatcher"
  }
}
