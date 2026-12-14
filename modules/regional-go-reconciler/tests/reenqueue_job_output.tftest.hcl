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
    "us-east4" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-east4/subnetworks/fixture"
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

run "reenqueue_job_defaults_to_the_first_region" {
  command = plan

  assert {
    condition     = output.reenqueue_job == { name = "fixture-wq-req-cron", region = "us-central1" }
    error_message = "Without primary-region, the reenqueue job runs in the first region."
  }
}

run "reenqueue_job_follows_primary_region" {
  command = plan

  variables {
    primary-region = "us-east4"
  }

  assert {
    condition     = output.reenqueue_job == { name = "fixture-wq-req-cron", region = "us-east4" }
    error_message = "With primary-region set, the reenqueue job runs in that region."
  }
}
