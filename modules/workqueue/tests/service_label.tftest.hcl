# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Run in CI by .github/workflows/tf-module-tests.yaml.
#
# Plan-only. The queue bucket and change topics default their service label to
# the reconciler service name so billing can attribute their spend; a caller's
# own service label wins.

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
    "us-east4" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-east4/subnetworks/fixture"
    }
  }
  concurrent-work = 1
  reconciler-service = {
    name = "fixture-reconciler"
  }
  team                  = "fixture"
  notification_channels = []
}

run "service_label_defaults_to_reconciler_service" {
  command = plan

  assert {
    condition     = google_storage_bucket.global-workqueue[0].labels["service"] == "fixture-reconciler"
    error_message = "the queue bucket must default its service label to the reconciler service name"
  }
  assert {
    condition     = length(google_pubsub_topic.global-object-change-notifications) == 2
    error_message = "every region needs a change topic"
  }
  assert {
    condition = alltrue([
      for t in google_pubsub_topic.global-object-change-notifications :
      t.labels["service"] == "fixture-reconciler"
    ])
    error_message = "every change topic must default its service label to the reconciler service name"
  }
}

run "caller_service_label_wins" {
  command = plan

  variables {
    labels = { service = "custom" }
  }

  assert {
    condition     = google_storage_bucket.global-workqueue[0].labels["service"] == "custom"
    error_message = "a caller-supplied service label must override the default on the bucket"
  }
  assert {
    condition = alltrue([
      for t in google_pubsub_topic.global-object-change-notifications :
      t.labels["service"] == "custom"
    ])
    error_message = "a caller-supplied service label must override the default on every change topic"
  }
}
