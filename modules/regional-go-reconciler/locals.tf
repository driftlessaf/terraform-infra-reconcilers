/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

locals {
  sa_prefix = "${var.name}-wq-"

  default_labels = {
    workqueue        = "${var.name}-wq"
    terraform-module = "workqueue"
  }

  squad_label = {
    squad = var.team
  }
  merged_labels = merge(local.default_labels, local.squad_label, var.labels)

  // Mirrors the regional-go-service default. Passing the caller's null straight
  // through would clear the sidecar resource clause instead of inheriting it.
  otel_resources = var.otel_resources != null ? var.otel_resources : {
    limits = {
      cpu    = "250m"
      memory = "512Mi"
    }
    cpu_idle          = null
    startup_cpu_boost = null
  }

  name                        = "${var.name}-wq"
  project_id                  = var.project_id
  regions                     = var.regions
  team                        = var.team
  product                     = var.product
  notification_channels       = var.notification_channels
  deletion_protection         = var.deletion_protection
  multi_regional_location     = var.multi_regional_location
  bucket_location             = var.multi_regional_location
  concurrent_work             = var.concurrent-work
  regional_concurrent_work    = var.regional-concurrent-work != null ? var.regional-concurrent-work : ceil(var.concurrent-work / length(var.regions))
  candidate_window_factor     = var.candidate-window-factor
  max_retry                   = var.max-retry
  enable_dead_letter_alerting = var.enable_dead_letter_alerting
  dead_letter_alert_threshold = var.dead_letter_alert_threshold
  dead_letter_alert_duration  = var.dead_letter_alert_duration
  receiver_ingress            = var.receiver_ingress
  error_event_ingress         = var.error_event_ingress
  trace_event_ingress         = var.trace_event_ingress
  // service_label_name is the default service label on the bucket and change
  // topics. It is the configured name, with no reference to the Cloud Run
  // service, so the bucket output can feed the reconciler's own environment.
  service_label_name = "${var.name}-rec"

  // In short mode, derive the name from module.reconciler so dispatcher-calls-target
  // implicitly waits for the reconciler Cloud Run service to exist. The value is
  // identical to "${var.name}-rec" (regional-go-service uses var.name verbatim) —
  // it's the dependency we want, not the string.
  reconciler_service_name = var.mode == "short" ? values(module.reconciler[0].names)[0] : "${var.name}-rec"
  cpu_idle                = var.workqueue_cpu_idle

  receiver_service_name   = "${var.name}-wq-rcv"
  dispatcher_service_name = "${var.name}-wq-dsp"
  reenqueue_job_name      = "${var.name}-wq-req"

  // dead_letter_alert_service_name is the service_name label the dead-letter
  // alert filters on. In long mode the standalone dispatcher service is not
  // created — the dispatcher runs inside the "${var.name}-rec" Cloud Run Job,
  // so the workqueue gauges carry the job's name (the CLOUD_RUN_JOB fallback
  // in go-driftlessaf's workqueue metrics), and filtering on the dispatcher
  // service name would match nothing. Same long-mode special case as the
  // reconciler dashboard's workqueue section.
  //
  // Long-mode contract: the gauge is emitted only while a per-minute job
  // execution is alive, and an idle execution exits in well under the sidecar's
  // 10s scrape interval. dispatcher-job therefore holds itself open for one
  // scrape whenever the dead-letter queue is non-empty, every reportEvery and
  // only then — so in long mode a present sample means "there is a backlog" and
  // silence means "there is not". The signal is deliberately coarse: the hold
  // keeps every container in the execution alive, sidecars included, so it is
  // paid at a cadence auto_close can absorb rather than on every tick.
  // auto_close is what turns the silence back into an all-clear, so it must
  // stay set, and must stay well above reportEvery, for this alert to behave.
  dead_letter_alert_service_name = var.mode == "long" ? local.reconciler_service_name : local.dispatcher_service_name

  // The service-level cap also limits instances across revisions during a

  // rollout, which Cloud Run may briefly exceed. Null leaves the per-revision

  // default and omits the service-level cap, which keeps any value already

  // deployed.
  dispatcher_scaling = {
    max_instances         = var.dispatcher_max_instances
    service_max_instances = var.dispatcher_max_instances
  }
  dispatcher_batch_size = var.batch-size != null ? var.batch-size : ceil(var.concurrent-work / length(var.regions))
  reenqueue_region      = coalesce(var.primary-region, keys(var.regions)[0])

  // By default the dispatcher runs as var.service_account in both modes, so it
  // needs no account of its own. With var.dedicated_dispatcher_service_account
  // the short-mode dispatcher gets one, and var.service_account, which then
  // runs only the reconciler, needs no access to the queue bucket.
  dedicated_dispatcher_sa   = var.dedicated_dispatcher_service_account && local.workqueue_enabled
  dispatcher_sa_email       = local.dedicated_dispatcher_sa ? google_service_account.dispatcher[0].email : var.service_account
  additional_bucket_members = local.dedicated_dispatcher_sa ? [] : ["serviceAccount:${var.service_account}"]
  // The dispatcher carries the reconciler's network tags whichever account it
  // runs as, so an egress firewall rule on the tags still covers it when it
  // has a dedicated account.
  dispatcher_network_tags = var.network_tags
  // A dedicated dispatcher account is this module's own, so it always gets its
  // observability grants; var.enable_observability_iam covers only the shared
  // account.
  dispatcher_observability_iam = local.dedicated_dispatcher_sa || var.enable_observability_iam
  dlq_operator_members         = var.dlq_operators
  queue_reader_members         = var.queue_readers
  reenqueue_invokers           = var.reenqueue_invokers

  // Setting var.reenqueue_schedule opts the workqueue into periodically
  // auto-draining its dead-letter queue on that cron; leaving it null keeps the
  // reenqueue job paused for manual invocation only (the historical default).
  reenqueue_schedule = coalesce(var.reenqueue_schedule, "0 0 * * *")
  reenqueue_paused   = var.paused == true || var.reenqueue_schedule == null
  dispatcher_paused  = var.paused

  // When shards > 1 the inline workqueue (bucket, receiver, dispatcher,
  // reenqueue, alerts) is replaced by hyperqueue instances.
  workqueue_enabled = var.shards == 1

  // In long mode the PubSub change trigger is replaced by the per-minute cron.
  dispatcher_change_trigger_enabled = var.paused != true && var.mode == "short" && local.workqueue_enabled
  // In long mode the HTTP-based cron trigger is replaced by a job invocation.
  dispatcher_cron_enabled = var.mode == "short" && local.workqueue_enabled
  // In long mode the reconciler is a Job, not a Service, so no run.invoker grant.
  dispatcher_calls_target_enabled = var.mode == "short" && local.workqueue_enabled
  // In long mode the dispatcher runs inside the Cloud Run Job, not a standalone service.
  dispatcher_service_enabled = var.mode == "short" && local.workqueue_enabled
}
