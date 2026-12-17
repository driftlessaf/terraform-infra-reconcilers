# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Run in CI by .github/workflows/tf-module-tests.yaml.
#
# Plan-only. The receiver serves QueueService under the queue's name, and the
# module outputs where each region's receiver is, so callers can be pointed at
# a queue by its name.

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

run "receiver_serves_the_queue_by_name" {
  command = plan

  override_resource {
    target          = module.receiver-service[0].module.this.google_cloud_run_v2_service.this["us-central1"]
    override_during = plan
    values = {
      uri = "https://fixture-rcv.run.app"
    }
  }

  assert {
    condition = one([
      for e in module.receiver-service[0].containers["us-central1"][0].env : e.value if e.name == "WORKQUEUE_NAME"
    ]) == "fixture"
    error_message = "the receiver must know the name of the queue it serves"
  }
  assert {
    condition     = output.queue_name == "fixture"
    error_message = "the output must name the queue the receiver serves"
  }
  assert {
    condition     = output.receiver-uris == tomap({ "us-central1" = "https://fixture-rcv.run.app" })
    error_message = "the output must map each region to the receiver service's URI"
  }
}

run "reenqueue_reaches_the_queue_through_the_receiver" {
  command = plan

  override_resource {
    target          = module.receiver-service[0].module.this.google_cloud_run_v2_service.this["us-central1"]
    override_during = plan
    values = {
      uri = "https://fixture-rcv.run.app"
    }
  }
  override_resource {
    target          = google_service_account.reenqueue[0]
    override_during = plan
    values          = { email = "reenqueue@fixture-project.iam.gserviceaccount.com" }
  }

  assert {
    condition = (
      local.reenqueue_env["WORKQUEUE_RECEIVER_URL"] == "https://fixture-rcv.run.app" &&
      local.reenqueue_env["WORKQUEUE_NAME"] == "fixture"
    )
    error_message = "the reenqueue job must be pointed at its region's receiver and the queue's name"
  }
  assert {
    condition = (
      google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver[0].location == "us-central1" &&
      google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver[0].role == "roles/run.invoker" &&
      google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver[0].member == "serviceAccount:reenqueue@fixture-project.iam.gserviceaccount.com"
    )
    error_message = "the reenqueue job must be allowed to call the receiver"
  }
  assert {
    condition     = !contains(keys(local.reenqueue_env), "WORKQUEUE_BUCKET")
    error_message = "the reenqueue job reaches its queue only through the receiver, never the bucket"
  }
}
