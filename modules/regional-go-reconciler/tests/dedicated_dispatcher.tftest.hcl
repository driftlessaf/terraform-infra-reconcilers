# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Run in CI by tf-module-tests, which also hands the verbose plans of this file
# to tests/check_dedicated_dispatcher.py (ci/tf-module-test.sh's plan-checker
# contract): assertions here can't read the nested Cloud Run services and IAM
# members, and that checker pins the identity each one renders.
#
# On mock providers, with no credentials. Every run but the last five plans with
# no state. The first two of those apply the default on mocks and plan the
# opt-in over it; the last three plan the handoff's second plan over the state
# step 4 leaves.
# The dispatcher's account has a known email at plan, so the checker can tell
# it from the reconciler's.

# Image references with a digest, which cosign_sign checks at apply.
mock_provider "ko" {
  mock_resource "ko_build" {
    defaults = {
      image_ref = "registry.example/fixture@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    }
  }
}
mock_provider "cosign" {
  mock_resource "cosign_sign" {
    defaults = {
      signed_ref = "registry.example/fixture@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    }
  }
}
# The other accounts' identities at apply, which IAM resources validate. They
# share one email that names neither the shared nor the dispatcher's account.
mock_provider "google" {
  mock_resource "google_service_account" {
    defaults = {
      email  = "mock-sa@fixture-project.iam.gserviceaccount.com"
      id     = "projects/fixture-project/serviceAccounts/mock-sa@fixture-project.iam.gserviceaccount.com"
      name   = "projects/fixture-project/serviceAccounts/mock-sa@fixture-project.iam.gserviceaccount.com"
      member = "serviceAccount:mock-sa@fixture-project.iam.gserviceaccount.com"
    }
  }
  # A project's Cloud Storage service agent never changes. Left to the mock,
  # each plan draws a new email, and the topic's authoritative binding would
  # seem to swap one member for another, which the handoff guard refuses.
  mock_data "google_storage_project_service_account" {
    defaults = {
      email_address = "service-0@gs-project-accounts.iam.gserviceaccount.com"
    }
  }
}
mock_provider "google-beta" {}
mock_provider "random" {}

override_resource {
  target          = google_service_account.dispatcher
  override_during = plan
  values = {
    email = "fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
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
  service_account       = "fixture@fixture-project.iam.gserviceaccount.com"
  notification_channels = []
  team                  = "fixture"
  error_event_ingress   = { name = "fixture-errors" }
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

# The default: the dispatcher runs as var.service_account. The checker pins the
# dispatcher's observability members for var.service_account at the addresses
# the input's upgrade note names.
run "shared_dispatcher_account" {
  command = plan

  assert {
    condition     = length(google_service_account.dispatcher) == 0 && local.dispatcher_sa_email == var.service_account
    error_message = "by default the dispatcher runs as var.service_account"
  }
  assert {
    condition     = output.dispatcher_service_account == var.service_account && !output.dedicated_dispatcher
    error_message = "by default the dispatcher_service_account output names var.service_account"
  }
}

run "dedicated_dispatcher_account" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
  }

  assert {
    condition     = local.dispatcher_sa_email == "fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
    error_message = "a dedicated dispatcher runs as its own account"
  }
  assert {
    condition     = output.dispatcher_service_account == "fixture-dispatcher@fixture-project.iam.gserviceaccount.com" && output.dedicated_dispatcher
    error_message = "the dispatcher_service_account output names the dedicated account, so a caller can refuse an apply that runs the dispatcher as var.service_account"
  }
  assert {
    condition     = keys(google_storage_bucket_iam_member.queue-writers) == ["dispatcher", "receiver"]
    error_message = "the dispatcher's own account takes the write grant, and var.service_account gets none"
  }
}

# A dedicated account is the module's own, so it gets its observability grants
# even when the caller manages var.service_account's.
run "dedicated_dispatcher_account_with_caller_managed_observability" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
    enable_observability_iam             = false
  }

  assert {
    condition     = local.dispatcher_observability_iam
    error_message = "the dedicated dispatcher account gets its observability grants"
  }
}

# Step 6's probe is the queue's own cron job pointed at the new revision's tag
# URL, so pausing the queue pauses the probe too, and the apply that pauses it
# puts the job back on the dispatcher's own URL.
run "pausing_the_queue_pauses_the_probe" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
    paused                               = true
  }

  assert {
    condition     = length(google_cloud_scheduler_job.cron) == 1 && alltrue([for job in google_cloud_scheduler_job.cron : job.paused])
    error_message = "pausing the queue pauses its cron job, which carries the probe"
  }
}

run "a_dedicated_dispatcher_account_is_refused_in_long_mode" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
    mode                                 = "long"
  }

  expect_failures = [var.dedicated_dispatcher_service_account]
}

run "a_dedicated_dispatcher_account_is_refused_when_sharded" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
    shards                               = 2
  }

  expect_failures = [var.dedicated_dispatcher_service_account]
}

run "sharded_dispatchers_report_their_own_accounts" {
  command = plan

  variables {
    shards = 2
  }

  # Each shard's standalone workqueue runs its dispatcher as an account of its
  # own, so no single email names them and none is var.service_account.
  assert {
    condition     = output.dispatcher_service_account == null && output.dedicated_dispatcher
    error_message = "when sharded, dispatcher_service_account is null and dedicated_dispatcher is true"
  }
}

run "long_mode_reports_the_shared_account" {
  command = plan

  variables {
    mode = "long"
  }

  assert {
    condition     = output.dispatcher_service_account == var.service_account && !output.dedicated_dispatcher
    error_message = "in long mode the reconciler job runs the dispatcher as var.service_account"
  }
}

# The runs below share state, so they stay last: the first applies the default
# on mocks, as an existing queue's state would hold it, and the next plans the
# opt-in over that state.
run "existing_shared_state" {
  command = apply
}

run "opt_in_over_existing_shared_state" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
  }
}

# The README's step 1 over the same state: the plan that targets the
# dispatcher's account. The account's account_id reads the ID suffix, which
# has no instance before the opt-in, so -target plans both creates; the
# checker requires check_dispatcher_handoff.py --create-account to pass it.
run "step_1_over_existing_shared_state" {
  command = plan

  variables {
    dedicated_dispatcher_service_account = true
  }

  plan_options {
    target = [google_service_account.dispatcher]
  }
}

# The README's step 5 plan, in a state of its own. terraform test can't run
# terraform state rm, so the default is applied with every handed-off entry
# left out instead. The checker requires that state to be exactly
# existing_shared_state's minus those entries, as step 4 would leave it, so a
# target that pulls one back in fails there. Then step 1's account is
# created, and the opt-in is planned over the result.
run "existing_shared_state_after_the_handoff" {
  command   = apply
  state_key = "detached"

  # The dispatcher's service reads each module's uri, which waits on its
  # authorize-calls grant, so targeting the service would apply the grant.
  # Overridden here, the modules apply nothing; the later runs plan them.
  override_module {
    target  = module.dispatcher-calls-target
    outputs = { uri = "https://fixture-target.example", deterministic_uri = null, invocation_grant = null }
  }
  override_module {
    target  = module.dispatcher-calls-error-broker
    outputs = { uri = "https://fixture-errors.example", deterministic_uri = null, invocation_grant = null }
  }

  plan_options {
    target = [
      google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver,
      google_cloud_scheduler_job.cron,
      google_project_service_identity.pubsub,
      google_pubsub_subscription.global-this,
      google_pubsub_topic.global-object-change-notifications,
      google_pubsub_topic_iam_binding.global-gcs-publishes-to-topic,
      google_service_account.change-trigger,
      google_service_account.cron-trigger,
      google_service_account.receiver,
      google_service_account.reenqueue,
      google_service_account_iam_binding.allow-pubsub-to-mint-tokens,
      google_storage_bucket.global-workqueue,
      google_storage_bucket_iam_member.queue-writers["receiver"],
      google_storage_bucket_iam_member.reenqueue-bucket-access,
      google_storage_notification.global-lease-release-notifications,
      google_storage_notification.global-object-change-notifications,
      module.change-trigger-calls-dispatcher,
      module.cron-trigger-calls-dispatcher,
      module.dispatcher-service[0].module.this.google_cloud_run_v2_service.this,
      module.receiver-service,
      module.reconciler,
      module.reenqueue,
    ]
  }
}

run "dispatcher_account_after_the_handoff" {
  command   = apply
  state_key = "detached"

  variables {
    dedicated_dispatcher_service_account = true
  }

  plan_options {
    target = [google_service_account.dispatcher]
  }

  # Every computed value fixed, so the mock gives apply what it gave plan.
  override_resource {
    target          = google_service_account.dispatcher
    override_during = plan
    values = {
      email           = "fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
      id              = "projects/fixture-project/serviceAccounts/fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
      name            = "projects/fixture-project/serviceAccounts/fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
      member          = "serviceAccount:fixture-dispatcher@fixture-project.iam.gserviceaccount.com"
      unique_id       = "100000000000000000001"
      deletion_policy = "DELETE"
    }
  }
}

run "opt_in_after_the_handoff" {
  command   = plan
  state_key = "detached"

  variables {
    dedicated_dispatcher_service_account = true
  }
}
