# Dead-letter reenqueue Cloud Run Job
# This job allows manual reenqueuing of dead-lettered workqueue items.

// Compute a suffix that satisfies the regex:
// ^[a-z](?:[-a-z0-9]{4,28}[a-z0-9])$
resource "random_string" "reenqueue" {
  count = local.workqueue_enabled ? 1 : 0

  length  = 30 - length(local.sa_prefix)
  special = false
  upper   = false
}

// Create a dedicated GSA for the reenqueue job.
resource "google_service_account" "reenqueue" {
  count   = local.workqueue_enabled ? 1 : 0
  project = local.project_id

  account_id   = "${local.sa_prefix}${random_string.reenqueue[0].result}"
  display_name = "Workqueue Reenqueue Job"
  description  = "The identity as which the workqueue reenqueue job runs for the ${local.name} workqueue."
}

// Authorize the reenqueue service account to read/write the bucket (for Enumerate and Queue)
resource "google_storage_bucket_iam_member" "reenqueue-bucket-access" {
  count = local.workqueue_enabled ? 1 : 0

  bucket = google_storage_bucket.global-workqueue[0].name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.reenqueue[0].email}"
}

locals {
  reenqueue_env = merge({
    "WORKQUEUE_MODE"        = "gcs"
    "WORKQUEUE_BUCKET"      = local.workqueue_enabled ? google_storage_bucket.global-workqueue[0].name : null
    "WORKQUEUE_CONCURRENCY" = local.concurrent_work
  }, { for entry in local.dispatch_control_env : entry.name => entry.value })
}

// The reenqueue cron job (paused by default, for manual invocation)
module "reenqueue" {
  count  = local.workqueue_enabled ? 1 : 0
  source = "chainguard-dev/common/infra//modules/cron"

  project_id         = local.project_id
  observability_role = var.observability_role
  name               = local.reenqueue_job_name
  region             = local.reenqueue_region
  service_account    = google_service_account.reenqueue[0].email

  importpath  = "chainguard.dev/terraform-infra-reconcilers/modules/workqueue/cmd/reenqueue"
  working_dir = "${path.module}/../.."

  # Paused by default (manual invocation only). A workqueue opts into periodically
  # auto-draining its dead-letter queue by setting local.reenqueue_schedule (via
  # the wrapper's var.reenqueue_schedule); when unset the job stays paused with a
  # placeholder schedule that never fires. Periodic reenqueue lets transient
  # dead-letters (e.g. an upstream 5xx that outlasts the retry budget) self-heal
  # without an operator; genuinely-permanent failures simply dead-letter again and
  # keep the alert firing.
  paused   = local.reenqueue_paused
  schedule = local.reenqueue_schedule

  # Additional IAM members allowed to execute the job (beyond the job's own
  # invoker SA), so operators can manually requeue dead-lettered items.
  invokers = local.reenqueue_invokers

  env = local.reenqueue_env

  # VPC access using the reenqueue region's network configuration, or its
  # regional-connector entry when one is set (mutually exclusive with
  # network_interfaces — see the cron module's vpc_access validation).
  #
  # This connector-or-network_interfaces ternary is duplicated in
  # ai-cicd/sandbox/iac/sessions/warmer.tf's warm_sweep module (same shape,
  # different variable/local names) — no shared module was worth the added
  # public surface for a 10-line pattern used by exactly two call sites, one
  # of them private. If this needs a third branch or another caller, revisit
  # both together rather than letting them drift.
  vpc_access = lookup(var.regional-connector, local.reenqueue_region, null) != null ? {
    network_interfaces = []
    connector          = var.regional-connector[local.reenqueue_region]
    egress             = "ALL_TRAFFIC" // This should not egress
    } : {
    network_interfaces = [{
      network    = local.regions[local.reenqueue_region].network
      subnetwork = local.regions[local.reenqueue_region].subnet
    }]
    connector = null
    egress    = "ALL_TRAFFIC" // This should not egress
  }

  team                  = local.team
  product               = local.product
  notification_channels = local.notification_channels
  deletion_protection   = local.deletion_protection

  resource_manager_tags = var.resource_manager_tags
  project_number        = var.project_number
  version               = "1.118.6"
}
