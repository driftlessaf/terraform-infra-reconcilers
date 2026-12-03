/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

locals {
  dispatch_control_env = var.dispatch_control == null ? [] : [
    { name = "WORKQUEUE_DISPATCH_CONTROL_BUCKET", value = var.dispatch_control.bucket },
    { name = "WORKQUEUE_DISPATCH_CONTROL_NAME", value = var.dispatch_control.name },
    { name = "WORKQUEUE_DISPATCH_CONTROL_MODE", value = var.dispatch_control.mode },
  ]
}

# The caller already authorizes its dispatcher identity. Reenqueue has its own
# identity, and needs only read access to the same control, never write access.
resource "google_storage_bucket_iam_member" "reenqueue-dispatch-control-reader" {
  count  = local.workqueue_enabled && var.dispatch_control != null ? 1 : 0
  bucket = var.dispatch_control.bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.reenqueue[0].email}"
}

# Standalone workqueues generate a dedicated dispatcher identity. Regional
# reconcilers share the caller's identity and its existing reader binding.
resource "google_storage_bucket_iam_member" "dispatcher-dispatch-control-reader" {
  count  = local.workqueue_enabled && local.dedicated_dispatcher_sa && var.dispatch_control != null ? 1 : 0
  bucket = var.dispatch_control.bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${local.dispatcher_sa_email}"
}
