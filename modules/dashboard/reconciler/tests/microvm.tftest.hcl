# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# Which microvm groups var.sections.microvm builds: a namespace builds the
# control-plane and agent-pod groups, the empty string the control-plane
# group alone, and null neither. The google provider is mocked so the plan
# stays offline.

mock_provider "google" {}

variables {
  project_id = "fixture-project"
  name       = "fixture"
}

run "namespace_builds_both_groups" {
  command = plan

  variables {
    sections = { microvm = "fixture-namespace" }
  }

  assert {
    condition     = length(module.microvm[0].sections) == 2
    error_message = "a namespace must build the control-plane and agent-pod groups"
  }

  assert {
    condition     = strcontains(jsonencode(module.microvm[0].sections), "microvm: agent pods (fixture-namespace)")
    error_message = "the agent-pod group must be titled with its namespace"
  }
}

run "empty_string_builds_control_plane_only" {
  command = plan

  variables {
    sections = { microvm = "" }
  }

  assert {
    condition     = length(module.microvm[0].sections) == 1
    error_message = "the empty string must build the control-plane group alone"
  }

  assert {
    condition     = !strcontains(jsonencode(module.microvm[0].sections), "microvm: agent pods")
    error_message = "the empty string must build no agent-pod group"
  }

  assert {
    condition     = length(module.microvm_dashboard) == 1
    error_message = "the empty string must still build the microvm dashboard"
  }
}

run "null_builds_no_microvm_dashboard" {
  command = plan

  assert {
    condition     = length(module.microvm) == 0 && length(module.microvm_dashboard) == 0
    error_message = "a null microvm section must build no microvm dashboard"
  }
}
