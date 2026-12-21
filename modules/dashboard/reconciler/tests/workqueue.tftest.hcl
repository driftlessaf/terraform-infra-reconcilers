# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# workqueue_time_to_drain passes through to the workqueue section's opt-in
# chart. It is off by default because adding a tile to every reconciler
# dashboard pushes those already at Cloud Monitoring's 50-widget limit over it.
#
# The google provider is mocked so the plan stays offline.

mock_provider "google" {}

variables {
  project_id = "fixture-project"
  name       = "fixture"
}

run "time_to_drain_off_by_default" {
  command = plan

  assert {
    condition     = !strcontains(output.json, "Estimated hours to drain queued work")
    error_message = "The time-to-drain chart must stay off unless workqueue_time_to_drain is set."
  }
}

run "time_to_drain_on" {
  command = plan

  variables {
    workqueue_time_to_drain = true
  }

  assert {
    condition     = strcontains(output.json, "Estimated hours to drain queued work")
    error_message = "workqueue_time_to_drain must add the time-to-drain chart to the workqueue section."
  }
}
