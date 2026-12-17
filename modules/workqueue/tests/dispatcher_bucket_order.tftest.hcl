# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
#
# Run in CI by .github/workflows/tf-module-tests.yaml.
#
# The dispatcher's WORKQUEUE_BUCKET reads the bucket name through the
# dedicated account's queue-writer grant. The value is the same bucket name
# either way, so no plan shows the difference: the reference is what makes a
# revision that runs as the dedicated account wait for its grant, and so
# dispatch as soon as it takes traffic. A plan doesn't record dependencies,
# so this reads the source. regional-go-reconciler links the same file.
#
# The real provider stores the grant's bucket as "b/<name>", so the reference
# must trim that prefix or the dispatcher reads a bucket that doesn't exist.
# A mock can't show it: bucket is a required argument, so a mock echoes the
# configured name and an override can't replace it. The source check below
# therefore requires the trimprefix as well as the reference.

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
    "us-east4" = {
      network = "projects/fixture-project/global/networks/fixture"
      subnet  = "projects/fixture-project/regions/us-east4/subnetworks/fixture"
    }
  }
  concurrent-work = 1
  reconciler-service = {
    name = "fixture-reconciler"
  }
  team                  = "fixture"
  notification_channels = []
}

run "the_dispatcher_waits_for_its_queue_grant" {
  command = plan

  assert {
    condition     = can(regex("name\\s*=\\s*\"WORKQUEUE_BUCKET\"[^}]*trimprefix\\(\\s*google_storage_bucket_iam_member\\.queue-writers\\[\"dispatcher\"\\]\\.bucket\\s*,\\s*\"b/\"\\s*\\)", file("${path.module}/dispatcher-service.tf")))
    error_message = "dispatcher-service.tf's WORKQUEUE_BUCKET must read trimprefix(google_storage_bucket_iam_member.queue-writers[\"dispatcher\"].bucket, \"b/\"): the reference orders the dedicated account's revision after its queue grant, and the provider stores the grant's bucket as \"b/<name>\"."
  }
  assert {
    condition     = google_storage_bucket_iam_member.queue-writers["dispatcher"].bucket == google_storage_bucket.global-workqueue[0].name
    error_message = "the dedicated account's queue grant must be on the queue bucket the dispatcher reads."
  }
}
