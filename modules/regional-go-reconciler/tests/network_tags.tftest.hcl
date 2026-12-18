# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# Plan-only tests pinning where network_tags lands. An egress firewall rule
# that targets the tags filters only what carries them, so a service that runs
# as service_account but misses the tags would egress unfiltered, with no plan
# or apply error. Each assertion reads the composed module's network_tags
# output, which regional-service and regional-go-cron read off the planned
# Cloud Run resource.
#
# Mock providers keep this fully offline: no credentials, no state.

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

# The reconciler and the dispatcher run as service_account, so both carry the
# tags. The receiver runs as its own account and stays untagged.
run "short_mode_tags_the_reconciler_and_the_dispatcher" {
  command = plan

  variables {
    network_tags = ["fixture-egress"]
  }

  assert {
    condition     = module.reconciler[0].network_tags["us-central1"] == tolist(["fixture-egress"])
    error_message = "the reconciler service must carry network_tags"
  }

  assert {
    condition     = module.dispatcher-service[0].network_tags["us-central1"] == tolist(["fixture-egress"])
    error_message = "the dispatcher service runs as service_account and must carry network_tags"
  }

  assert {
    condition     = module.receiver-service[0].network_tags["us-central1"] == null
    error_message = "the receiver runs as its own account and must stay untagged"
  }
}

# A dedicated dispatcher account changes who the dispatcher runs as, not
# what its egress is, so it keeps the tags; untagged, it would egress outside
# a firewall rule on them.
run "a_dedicated_dispatcher_keeps_the_tags" {
  command = plan

  variables {
    network_tags                         = ["fixture-egress"]
    dedicated_dispatcher_service_account = true
  }

  assert {
    condition     = local.dedicated_dispatcher_sa
    error_message = "this run must exercise the dedicated dispatcher account"
  }

  assert {
    condition     = module.dispatcher-service[0].network_tags["us-central1"] == tolist(["fixture-egress"])
    error_message = "a dispatcher on its own account must still carry network_tags"
  }

  assert {
    condition     = module.receiver-service[0].network_tags["us-central1"] == null
    error_message = "the receiver runs as its own account and must stay untagged"
  }
}

run "long_mode_tags_the_reconciler_job" {
  command = plan

  variables {
    mode         = "long"
    network_tags = ["fixture-egress"]
  }

  assert {
    condition     = module.reconciler-job[0].network_tags["us-central1"] == tolist(["fixture-egress"])
    error_message = "the long-mode reconciler job must carry network_tags"
  }

  assert {
    condition     = module.receiver-service[0].network_tags["us-central1"] == null
    error_message = "the receiver runs as its own account and must stay untagged"
  }
}

# vpc_egress lets a caller's test read the planned egress and tags of every
# resource without reaching into this module's children.
run "vpc_egress_reports_each_resource_in_short_mode" {
  command = plan

  variables {
    egress       = "ALL_TRAFFIC"
    network_tags = ["fixture-egress"]
  }

  assert {
    condition = (
      output.vpc_egress.reconciler["us-central1"].egress == "ALL_TRAFFIC" &&
      output.vpc_egress.reconciler["us-central1"].network_tags == tolist(["fixture-egress"])
    )
    error_message = "vpc_egress must report the reconciler service's planned egress and tags"
  }

  assert {
    condition = (
      output.vpc_egress.dispatcher["us-central1"].egress == module.dispatcher-service[0].access_policy["us-central1"].egress &&
      output.vpc_egress.dispatcher["us-central1"].network_tags == tolist(["fixture-egress"])
    )
    error_message = "vpc_egress must report the dispatcher service's planned egress and tags"
  }

  assert {
    condition     = output.vpc_egress.receiver["us-central1"].network_tags == null
    error_message = "vpc_egress must report the receiver untagged"
  }
}

run "vpc_egress_reports_the_job_in_long_mode" {
  command = plan

  variables {
    mode         = "long"
    egress       = "ALL_TRAFFIC"
    network_tags = ["fixture-egress"]
  }

  assert {
    condition = (
      output.vpc_egress.reconciler["us-central1"].egress == "ALL_TRAFFIC" &&
      output.vpc_egress.reconciler["us-central1"].network_tags == tolist(["fixture-egress"])
    )
    error_message = "vpc_egress must report the reconciler job's planned egress and tags"
  }

  assert {
    condition     = output.vpc_egress.dispatcher == null
    error_message = "long mode runs no dispatcher service"
  }
}

# Unset, nothing is tagged, so existing callers plan no change.
run "unset_tags_leave_every_service_untagged" {
  command = plan

  assert {
    condition = (
      module.reconciler[0].network_tags["us-central1"] == null &&
      module.dispatcher-service[0].network_tags["us-central1"] == null &&
      module.receiver-service[0].network_tags["us-central1"] == null
    )
    error_message = "network_tags left unset must leave every service untagged"
  }
}

# The sharded workqueue's dispatchers take no tags, so a firewall rule on the
# tags would miss them.
run "sharded_workqueue_refuses_tags" {
  command = plan

  variables {
    shards       = 2
    network_tags = ["fixture-egress"]
  }

  expect_failures = [
    var.network_tags,
  ]
}

# A connector region egresses through the connector's VMs, which carry no tags,
# so a firewall rule on the tags would miss it.
run "connector_refuses_tags" {
  command = plan

  variables {
    network_tags = ["fixture-egress"]
    regional-connector = {
      "us-central1" = "projects/host-project/locations/us-central1/connectors/cr-egress-us-central1"
    }
  }

  expect_failures = [
    var.network_tags,
  ]
}
