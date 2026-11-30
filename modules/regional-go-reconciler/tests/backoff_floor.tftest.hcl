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

run "long_mode_backoff_floor_is_absent_by_default" {
  command = plan

  variables {
    mode = "long"
  }

  assert {
    condition     = length([for e in local.long_mode_dispatcher_env : e if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == 0
    error_message = "with the option off the long-mode dispatcher environment must not name the backoff floor, so an existing queue is not redeployed"
  }
}

run "long_mode_backoff_floor_is_forwarded" {
  command = plan

  variables {
    mode          = "long"
    backoff_floor = true
  }

  assert {
    condition     = one([for e in local.long_mode_dispatcher_env : e.value if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == "true"
    error_message = "the configured backoff floor was not forwarded to the long-mode dispatcher"
  }
}

run "short_mode_backoff_floor_is_absent_by_default" {
  command = plan

  assert {
    condition     = length([for e in local.short_mode_dispatcher_env : e if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == 0
    error_message = "with the option off the short-mode dispatcher environment must not name the backoff floor"
  }
}

run "short_mode_backoff_floor_is_forwarded" {
  command = plan

  variables {
    backoff_floor = true
  }

  assert {
    condition     = one([for e in local.short_mode_dispatcher_env : e.value if e.name == "WORKQUEUE_BACKOFF_FLOOR"]) == "true"
    error_message = "the configured backoff floor was not forwarded to the short-mode dispatcher"
  }
}

run "sharded_backoff_floor_is_off_by_default" {
  command = plan

  variables {
    shards = 2
  }

  assert {
    condition = length(module.workqueue-sharded[0].backoff_floor) == 2 && alltrue([
      for shard, on in module.workqueue-sharded[0].backoff_floor : on == false
    ])
    error_message = "with the option off no shard workqueue may keep a failed key's backoff"
  }
}

run "sharded_backoff_floor_is_forwarded" {
  command = plan

  variables {
    shards        = 2
    backoff_floor = true
  }

  assert {
    condition = length(module.workqueue-sharded[0].backoff_floor) == 2 && alltrue([
      for shard, on in module.workqueue-sharded[0].backoff_floor : on == true
    ])
    error_message = "the configured backoff floor was not forwarded to every shard workqueue"
  }
}
