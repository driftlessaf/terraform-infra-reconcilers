locals {
  long_mode_dispatcher_env = var.mode == "long" ? concat([
    { name = "WORKQUEUE_MODE", value = "gcs" },
    { name = "WORKQUEUE_CONCURRENCY", value = tostring(local.concurrent_work) },
    { name = "WORKQUEUE_OWNER_CONCURRENCY", value = tostring(coalesce(local.regional_concurrent_work, 0)) },
    { name = "WORKQUEUE_CANDIDATE_WINDOW_FACTOR", value = tostring(local.candidate_window_factor) },
    { name = "WORKQUEUE_MAX_RETRY", value = tostring(local.max_retry) },
    { name = "WORKQUEUE_BATCH_SIZE", value = tostring(local.dispatcher_batch_size) },
    { name = "WORKQUEUE_NAME", value = local.name },
    { name = "WORKQUEUE_TARGET", value = "http://localhost:8081" },
    { name = "WORKQUEUE_BUCKET", value = google_storage_bucket.global-workqueue[0].name },
    { name = "WORKQUEUE_SCHEDULED_WAIT_WARNING_THRESHOLD", value = var.scheduled_wait_warning_threshold },
    { name = "WORKQUEUE_CLAIM_WINDOW", value = var.claim_window },
    { name = "WORKQUEUE_CLAIM_POLL", value = var.claim_poll },
    { name = "WORKQUEUE_JOB_TIMEOUT", value = var.job_timeout },
    { name = "METRICS_PORT", value = "2113" },
    ], var.schedule == "* * * * *" ? [] : [
    // The dispatcher's default dead-letter report gate fires only on 5-minute
    // wall-clock marks, which executions on a sparser schedule, starting minutes
    // after their tick, can miss every time. Report from every idle execution.
    { name = "WORKQUEUE_REPORT_EVERY", value = "1m" },
    ], var.backoff_floor ? [
    // Set only when the option is on. The dispatcher reads an unset variable as
    // false, so a queue that leaves the option off keeps the environment it had.
    { name = "WORKQUEUE_BACKOFF_FLOOR", value = "true" },
  ] : []) : []

  job_cronspec = { for k in keys(var.regions) : k => {
    schedule = var.schedule
    paused   = var.paused == true
  } }

  // Cloud Run Jobs receive empty_dir volumes only, projected from var.volumes.
  // csi and secret entries and var.regional-volumes stay service-only:
  // regional-go-cron has no csi or secret shape, and the job runs the same
  // containers in every region.
  job_volumes = var.mode == "long" ? [for v in var.volumes : {
    name      = v.name
    empty_dir = v.empty_dir
  } if v.empty_dir != null] : []
}

// Long-mode reconciler: a Cloud Run Job that fires once per var.schedule tick.
// The dispatcher-job container claims keys (once at startup, or through
// var.claim_window) and exits when the last one finishes; user reconciler
// containers run as sidecars on localhost:8081.

module "reconciler-job" {
  count              = var.mode == "long" ? 1 : 0
  source             = "chainguard-dev/common/infra//modules/regional-go-cron"
  observability_role = var.observability_role

  project_id = var.project_id
  // Single source of truth for the job name: local.reconciler_service_name is
  // "${var.name}-rec" in long mode, and the dead-letter alert filters the
  // workqueue gauges on exactly this string (the CLOUD_RUN_JOB-derived
  // service_name label). Referencing the local keeps the job name and the
  // alert filter from drifting apart — a rename here must move the alert too.
  name               = local.reconciler_service_name
  service_account    = var.service_account
  team               = var.team
  product            = var.product
  egress             = var.egress
  regional-connector = var.regional-connector
  network_tags       = var.network_tags

  # Long-mode reconciler also runs as the shared var.service_account; defer its
  # observability grants to the caller when it opts in, same as the short-mode
  # reconciler and dispatcher services.
  enable_observability_iam = var.enable_observability_iam

  regions = var.regions

  regional-cronspec = local.job_cronspec
  invokers          = var.reconciler_invokers

  containers = merge(
    // Dispatcher-job as the entry-point container.
    {
      "dispatcher" = {
        source = {
          working_dir = "${path.module}/../.."
          importpath  = "chainguard.dev/terraform-infra-reconcilers/modules/workqueue/cmd/dispatcher-job"
        }
        resources = { limits = { cpu = "1", memory = "512Mi" } }
        env       = local.long_mode_dispatcher_env
        regional-env = concat([
          {
            # Recorded on each key this dispatcher claims, so in-progress
            # work can be attributed to a region.
            name  = "WORKQUEUE_OWNER"
            value = { for k in keys(var.regions) : k => k }
          },
          ], local.error_event_ingress != null ? [{
            name  = "ERROR_EVENT_INGRESS_URI"
            value = { for k, v in module.dispatcher-calls-error-broker : k => v.uri }
        }] : [])
      }
    },
    // Reconciler containers with PORT injected so they listen on the sidecar port.
    // Field-wise copy required: var.containers uses the regional-go-service schema
    // with typed startup_probe/liveness_probe objects that are incompatible with
    // regional-go-cron's optional(any). Both are nulled out — Cloud Run Jobs don't
    // support probes. cpu_idle and startup_cpu_boost are silently ignored by jobs.
    { for k, v in local.containers_plus_trace_env : k => {
      source            = v.source
      command           = v.command
      args              = v.args
      ports             = v.ports
      resources         = v.resources
      env               = concat(v.env, [{ name = "PORT", value = "8081" }])
      regional-env      = v.regional-env
      regional-cpu-idle = v.regional-cpu-idle
      volume_mounts     = v.volume_mounts
      startup_probe     = null
      liveness_probe    = null
    } },
  )

  volumes      = local.job_volumes
  launch_stage = var.launch_stage

  // Job containers have no cpu_idle or startup_cpu_boost, so only limits carry
  // over. An unset otel_resources stays null so regional-go-cron applies its
  // own default rather than the service-mode one in local.otel_resources.
  otel_resources = var.otel_resources != null ? { limits = var.otel_resources.limits } : null

  timeout               = var.job_timeout
  max_retries           = 0
  deletion_protection   = var.deletion_protection
  notification_channels = var.notification_channels
  labels                = merge({ "service" : local.reconciler_service_name }, var.labels)

  resource_manager_tags = var.resource_manager_tags
  project_number        = var.project_number
  version               = "1.132.3"
}
