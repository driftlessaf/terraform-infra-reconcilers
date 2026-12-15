# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# Plan-only tests through the real child modules with mocked providers.
mock_provider "ko" {}
mock_provider "cosign" {}
mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "random" {}

variables {
  project_id = "fixture-project"
  name       = "fixture-pr"
  regions = {
    "us-central1" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-central1/subnetworks/fixture"
    }
  }
  broker = {
    "us-central1" = "shared-us-central1"
  }
  filters               = [{ type = "dev.chainguard.github.pull_request" }]
  extension_key         = "pullrequesturl"
  workqueue             = { name = "fixture-rcv" }
  notification_channels = []
  team                  = "fixture"
}

# A mocked service account email is unknown at plan; this makes the module's
# own account a known value the runs can compare.
override_resource {
  target          = google_service_account.subscriber
  override_during = plan
  values          = { email = "fixture-pr-sub@fixture-project.iam.gserviceaccount.com" }
}

run "defaults_keep_the_module_account_and_request_based_cpu" {
  command = plan

  assert {
    condition     = length(google_service_account.subscriber) == 1
    error_message = "the module must create its own account when service_account is unset"
  }

  assert {
    condition = (
      output.subscriber_service_account == "fixture-pr-sub@fixture-project.iam.gserviceaccount.com" &&
      output.subscriber.service_account == "fixture-pr-sub@fixture-project.iam.gserviceaccount.com"
    )
    error_message = "the outputs must name the module's own account when service_account is unset"
  }

  assert {
    condition     = module.subscriber-calls-workqueue["us-central1"].invocation_grant.member == "serviceAccount:fixture-pr-sub@fixture-project.iam.gserviceaccount.com"
    error_message = "the workqueue grant must go to the module's own account when service_account is unset"
  }

  assert {
    condition     = nonsensitive(module.subscriber.containers["us-central1"][0].resources[0].cpu_idle) == true
    error_message = "the subscriber must keep request-based CPU when cpu_idle is unset"
  }
}

run "caller_account_replaces_the_module_account" {
  command = plan

  variables {
    service_account = { email = "mirror@fixture-project.iam.gserviceaccount.com" }
  }

  assert {
    condition     = length(google_service_account.subscriber) == 0
    error_message = "the module must create no account when service_account is set"
  }

  assert {
    condition = (
      output.subscriber_service_account == "mirror@fixture-project.iam.gserviceaccount.com" &&
      output.subscriber.service_account == "mirror@fixture-project.iam.gserviceaccount.com"
    )
    error_message = "the outputs must name the caller's account"
  }

  assert {
    condition     = module.subscriber-calls-workqueue["us-central1"].invocation_grant.member == "serviceAccount:mirror@fixture-project.iam.gserviceaccount.com"
    error_message = "the workqueue grant must go to the caller's account"
  }
}

run "cpu_idle_false_allocates_cpu_outside_requests" {
  command = plan

  variables {
    cpu_idle = { "us-central1" = false }
  }

  assert {
    condition     = nonsensitive(module.subscriber.containers["us-central1"][0].resources[0].cpu_idle) == false
    error_message = "a region's cpu_idle = false must reach the subscriber container there"
  }
}

run "empty_service_account_is_rejected" {
  command = plan

  variables {
    service_account = { email = "" }
  }

  expect_failures = [var.service_account]
}
