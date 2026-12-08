# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# The alert fires above the threshold, so a caller that must hear about a
# single dead-lettered key sets dead_letter_alert_threshold = 0. These runs
# pin the comparison that makes 0 mean "one or more".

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

run "zero_threshold_alerts_on_one_key" {
  command = plan

  variables {
    dead_letter_alert_threshold = 0
  }

  assert {
    condition     = google_monitoring_alert_policy.dead_letter_queue[0].conditions[0].condition_threshold[0].threshold_value == 0
    error_message = "dead_letter_alert_threshold must reach the alert condition's threshold_value."
  }
  assert {
    condition     = google_monitoring_alert_policy.dead_letter_queue[0].conditions[0].condition_threshold[0].comparison == "COMPARISON_GT"
    error_message = "The alert must fire above the threshold: callers set 0 to alert on a single dead-lettered key."
  }
  assert {
    condition     = output.dead_letter_alert_condition == { comparison = "COMPARISON_GT", threshold_value = 0 }
    error_message = "The dead_letter_alert_condition output must report the alert condition callers' tests assert on."
  }
}

run "disabled_alert_reports_no_condition" {
  command = plan

  variables {
    enable_dead_letter_alerting = false
  }

  assert {
    condition     = output.dead_letter_alert_condition == null
    error_message = "With the alert disabled, dead_letter_alert_condition must be null."
  }
}
