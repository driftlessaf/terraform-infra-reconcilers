# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

mock_provider "ko" {}
mock_provider "cosign" {}
mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "random" {}

variables {
  project_id = "fixture-project"
  name       = "fixture"
  regions = {
    "us-central1" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-central1/subnetworks/fixture"
    }
  }
  service_account       = "fixture@fixture-project.iam.gserviceaccount.com"
  notification_channels = []
  team                  = "fixture"
  containers = {
    "main" = {
      source = {
        working_dir = "."
        importpath  = "example.com/fixture/cmd/app"
      }
      ports = [{ container_port = 8080 }]
    }
  }
}


run "unset_dispatch_control_preserves_existing_env" {
  command = plan
  assert {
    condition     = length(local.dispatch_control_env) == 0 && length(google_storage_bucket_iam_member.reenqueue-dispatch-control-reader) == 0
    error_message = "An unconfigured queue must add no control settings or IAM."
  }
}
run "short_dispatch_and_reenqueue_share_control" {
  command = plan
  variables { dispatch_control = { bucket = "controls", name = "fixture.dispatch", mode = "enforce" } }
  assert {
    condition     = alltrue([for setting in local.dispatch_control_env : contains(local.short_mode_dispatcher_env, setting)]) && length(google_storage_bucket_iam_member.reenqueue-dispatch-control-reader) == 1 && length(google_storage_bucket_iam_member.dispatcher-dispatch-control-reader) == 0
    error_message = "The short dispatcher needs every gate setting; only dedicated reenqueue needs a new reader grant."
  }
}
run "long_dispatch_polls_share_control" {
  command = plan
  variables {
    mode             = "long"
    dispatch_control = { bucket = "controls", name = "fixture.dispatch", mode = "enforce" }
  }
  assert {
    condition     = alltrue([for setting in local.dispatch_control_env : contains(local.long_mode_dispatcher_env, setting)])
    error_message = "Long-mode dispatcher must get the same gate settings as short mode and reenqueue."
  }
}
run "unsupported_sharded_dispatch_control_fails" {
  command = plan
  variables {
    shards           = 2
    dispatch_control = { bucket = "controls", name = "fixture.dispatch", mode = "enforce" }
  }
  expect_failures = [var.dispatch_control]
}
