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
  notification_channels = ["projects/fixture-project/notificationChannels/1"]
}

run "no_reminders_by_default" {
  command = plan

  assert {
    condition     = length(google_monitoring_alert_policy.dead_letter_queue[0].alert_strategy[0].notification_channel_strategy) == 0
    error_message = "Without dead_letter_alert_renotify_interval, the alert sends no reminders."
  }
}

run "reminders_go_to_every_channel" {
  command = plan

  variables {
    dead_letter_alert_renotify_interval = "86400s"
  }

  assert {
    condition = google_monitoring_alert_policy.dead_letter_queue[0].alert_strategy[0].notification_channel_strategy == tolist([{
      notification_channel_names = tolist(["projects/fixture-project/notificationChannels/1"])
      renotify_interval          = "86400s"
    }])
    error_message = "With dead_letter_alert_renotify_interval set, the alert reminds every notification channel at that interval."
  }
}

run "interval_outside_the_api_range_is_rejected" {
  command = plan

  variables {
    dead_letter_alert_renotify_interval = "600s"
  }

  expect_failures = [var.dead_letter_alert_renotify_interval]
}

run "interval_in_other_units_is_rejected" {
  command = plan

  variables {
    dead_letter_alert_renotify_interval = "24h"
  }

  expect_failures = [var.dead_letter_alert_renotify_interval]
}
