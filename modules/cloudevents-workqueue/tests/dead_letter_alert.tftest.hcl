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
  name       = "fixture-dl"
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
  broker = {
    "us-central1" = "shared-us-central1"
    "us-east4"    = "shared-us-east4"
  }
  filters               = [{ type = "dev.chainguard.fixture" }]
  extension_key         = "fixturekey"
  workqueue             = { name = "fixture-rcv" }
  notification_channels = []
  team                  = "fixture"
}

run "no_dead_letter_alert_by_default" {
  command = plan

  assert {
    condition     = length(output.dead_letter_alerts) == 2 && alltrue([for a in values(output.dead_letter_alerts) : a == null])
    error_message = "triggers must not alert on dead letters unless alert_on_dead_letter is set"
  }
}

run "dead_letter_alert_on_every_trigger" {
  command = plan

  variables {
    alert_on_dead_letter            = true
    dead_letter_alert_documentation = "Fixture runbook."
  }

  assert {
    condition     = length(output.dead_letter_alerts) == 2 && alltrue([for a in values(output.dead_letter_alerts) : a != null])
    error_message = "every trigger must get a dead-letter alert when alert_on_dead_letter is set"
  }

  assert {
    condition     = alltrue([for a in values(output.dead_letter_alerts) : a.documentation == "Fixture runbook."])
    error_message = "every trigger's dead-letter alert must carry dead_letter_alert_documentation"
  }
}
