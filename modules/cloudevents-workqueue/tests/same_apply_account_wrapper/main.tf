# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# A caller that creates its account in the same apply, so the email it passes
# is unknown at plan.

terraform {
  required_version = ">= 1.9"

  required_providers {
    cosign = { source = "chainguard-dev/cosign" }
    google = {
      source  = "hashicorp/google"
      version = ">= 8.7.0"
    }
    random = { source = "hashicorp/random" }
    # Declare transitive providers so test mocks attach at this root.
    ko          = { source = "ko-build/ko" }
    google-beta = { source = "hashicorp/google-beta" }
  }
}

resource "google_service_account" "caller" {
  project    = "fixture-project"
  account_id = "fixture-caller"
}

module "cloudevents-workqueue" {
  source = "../.."

  project_id = "fixture-project"
  name       = "fixture-pr"
  regions = {
    "us-central1" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-central1/subnetworks/fixture"
    }
  }
  broker                = { "us-central1" = "shared-us-central1" }
  filters               = [{ type = "dev.chainguard.github.pull_request" }]
  extension_key         = "pullrequesturl"
  workqueue             = { name = "fixture-rcv" }
  notification_channels = []
  team                  = "fixture"

  service_account = { email = google_service_account.caller.email }
}
