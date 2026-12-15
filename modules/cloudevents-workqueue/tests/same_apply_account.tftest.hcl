# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0

# Plan-only test through the real child modules with mocked providers.
mock_provider "ko" {}
mock_provider "cosign" {}
mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "random" {}

# A mocked service account email is unknown at plan, as a real one is before
# its first apply. The module's own account is counted on whether
# service_account is set, so the plan only succeeds if that stays known.
run "account_created_in_the_same_apply" {
  command = plan

  module {
    source = "./tests/same_apply_account_wrapper"
  }
}
