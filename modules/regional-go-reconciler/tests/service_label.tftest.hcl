# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# The queue bucket and change topics default their service label to the
# configured "<name>-rec" name. The label must not read the Cloud Run service
# output, or a container environment that reads the bucket output forms a cycle.

mock_provider "ko" {}
mock_provider "cosign" {}
mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "random" {}

variables {
  project_id = "fixture-project"
  name       = "fixture"
  mode       = "short"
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

run "short_mode_default_label" {
  command = plan

  assert {
    condition     = google_storage_bucket.global-workqueue[0].labels["service"] == "fixture-rec"
    error_message = "bucket must default its service label to the configured reconciler name"
  }
}

run "caller_label_wins" {
  command = plan

  variables {
    labels = { service = "custom" }
  }

  assert {
    condition     = google_storage_bucket.global-workqueue[0].labels["service"] == "custom"
    error_message = "a caller-supplied service label must override the default"
  }
}

# A caller whose container environment reads the module's bucket output. If
# the bucket label read the Cloud Run service output, this plan would fail
# with a dependency cycle.
run "container_env_reads_bucket_output" {
  command = plan

  module {
    source = "./tests/bucket_env_wrapper"
  }
}

run "long_mode_default_label" {
  command = plan

  variables {
    mode = "long"
  }

  assert {
    condition     = google_storage_bucket.global-workqueue[0].labels["service"] == "fixture-rec"
    error_message = "long mode must keep the bucket with the default service label"
  }
}
