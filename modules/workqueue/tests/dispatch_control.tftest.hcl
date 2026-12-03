# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

mock_provider "google" {
  mock_data "google_project" {
    defaults = { number = "123456789" }
  }
  mock_data "google_storage_project_service_account" {
    defaults = { email_address = "gcs@fixture-project.iam.gserviceaccount.com" }
  }
}
mock_provider "google-beta" {}
mock_provider "null" {}
mock_provider "random" {
  mock_resource "random_string" {
    override_during = plan
    defaults        = { result = "abc123" }
  }
}

override_resource {
  target          = google_service_account.dispatcher[0]
  override_during = plan
  values          = { email = "dispatcher@fixture-project.iam.gserviceaccount.com" }
}
override_resource {
  target          = google_service_account.reenqueue[0]
  override_during = plan
  values          = { email = "reenqueue@fixture-project.iam.gserviceaccount.com" }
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
  concurrent-work       = 1
  reconciler-service    = { name = "fixture-reconciler" }
  team                  = "fixture"
  notification_channels = []
}

run "unset_control_adds_no_readers_or_settings" {
  command = plan
  assert {
    condition     = length(google_storage_bucket_iam_member.dispatcher-dispatch-control-reader) == 0 && length(google_storage_bucket_iam_member.reenqueue-dispatch-control-reader) == 0 && length(local.dispatch_control_env) == 0
    error_message = "An unconfigured standalone workqueue must retain its existing IAM and environment."
  }
}

run "standalone_dispatch_and_reenqueue_are_gated" {
  command = plan
  variables {
    dispatch_control = { bucket = "fixture-controls", name = "fixture.dispatch", mode = "enforce" }
  }
  assert {
    condition = (
      length(google_storage_bucket_iam_member.dispatcher-dispatch-control-reader) == 1 &&
      google_storage_bucket_iam_member.dispatcher-dispatch-control-reader[0].bucket == "fixture-controls" &&
      google_storage_bucket_iam_member.dispatcher-dispatch-control-reader[0].role == "roles/storage.objectViewer" &&
      google_storage_bucket_iam_member.dispatcher-dispatch-control-reader[0].member == "serviceAccount:dispatcher@fixture-project.iam.gserviceaccount.com" &&
      length(google_storage_bucket_iam_member.reenqueue-dispatch-control-reader) == 1 &&
      google_storage_bucket_iam_member.reenqueue-dispatch-control-reader[0].bucket == "fixture-controls" &&
      google_storage_bucket_iam_member.reenqueue-dispatch-control-reader[0].role == "roles/storage.objectViewer" &&
      google_storage_bucket_iam_member.reenqueue-dispatch-control-reader[0].member == "serviceAccount:reenqueue@fixture-project.iam.gserviceaccount.com"
    )
    error_message = "Both dedicated identities need read-only access to the configured control bucket."
  }
  assert {
    condition = alltrue([
      for name, value in {
        WORKQUEUE_DISPATCH_CONTROL_BUCKET = "fixture-controls"
        WORKQUEUE_DISPATCH_CONTROL_NAME   = "fixture.dispatch"
        WORKQUEUE_DISPATCH_CONTROL_MODE   = "enforce"
        } : (
        one([for entry in local.short_mode_dispatcher_env : entry.value if entry.name == name]) == value &&
        local.reenqueue_env[name] == value
      )
    ])
    error_message = "The standalone dispatcher and reenqueue job must receive all three control settings."
  }
}
