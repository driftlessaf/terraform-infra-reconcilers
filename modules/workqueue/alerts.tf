locals {
  // dead_letter_error_log_filter finds the failures behind the dead-lettered
  // keys. The reconciler is a Cloud Run Service in short mode and a Job in long
  // mode, and in short mode the dispatcher that parked the key is a third
  // resource, so match every candidate name against both resource labels.
  dead_letter_error_log_filter = <<-EOT
    (resource.labels.service_name="${local.reconciler_service_name}"
     OR resource.labels.job_name="${local.reconciler_service_name}"
     OR resource.labels.service_name="${local.dead_letter_alert_service_name}"
     OR resource.labels.job_name="${local.dead_letter_alert_service_name}")
    severity>=ERROR
  EOT

  // The condition is COMPARISON_GT, so the alert fires at this many keys.
  dead_letter_alert_min_keys = floor(local.dead_letter_alert_threshold) + 1

  dead_letter_urls = local.workqueue_enabled ? {
    bucket = "https://console.cloud.google.com/storage/browser/${google_storage_bucket.global-workqueue[0].name}/dead-letter?project=${local.project_id}"
    // The console reads a + in the query as a literal +, so spaces go as %20.
    error_logs = "https://console.cloud.google.com/logs/query;query=${replace(urlencode(local.dead_letter_error_log_filter), "+", "%20")};duration=P7D?project=${local.project_id}"
    reenqueue  = "https://console.cloud.google.com/run/jobs/details/${local.reenqueue_region}/${module.reenqueue[0].name}/executions?project=${local.project_id}"
  } : null
}

resource "google_monitoring_alert_policy" "dead_letter_queue" {
  count = coalesce(local.max_retry, 0) > 0 && local.enable_dead_letter_alerting && local.workqueue_enabled ? 1 : 0

  project      = local.project_id
  display_name = "Workqueue dead-lettered keys ${local.name}"
  combiner     = "OR"
  severity     = "ERROR"

  # auto_close is the all-clear for the long-mode dispatcher, which publishes
  # the gauge only while it has a backlog to report, and then only every
  # reportEvery (see dispatcher-job's scrapeSignal): a drained queue goes
  # silent, and this is what closes the incident. Measured in prod, the incident
  # closes 61 minutes after the last sample — the timer runs from that sample,
  # with none of the grace the missing-data docs suggest. So this must stay
  # comfortably above dispatcher-job's reportEvery, or a healthy queue with a
  # standing backlog will flap.
  alert_strategy {
    auto_close = "3600s"

    dynamic "notification_channel_strategy" {
      for_each = var.dead_letter_alert_renotify_interval == null ? [] : [var.dead_letter_alert_renotify_interval]

      content {
        notification_channel_names = local.notification_channels
        renotify_interval          = notification_channel_strategy.value
      }
    }
  }

  conditions {
    display_name = "Workqueue dead-letter queue ${local.name}"

    condition_threshold {
      comparison      = "COMPARISON_GT"
      threshold_value = local.dead_letter_alert_threshold
      duration        = local.dead_letter_alert_duration

      filter = <<EOT
        resource.type = "prometheus_target"
        AND metric.type = "prometheus.googleapis.com/workqueue_dead_lettered_keys/gauge"
        AND metric.label."service_name" = "${local.dead_letter_alert_service_name}"
      EOT

      # The dead-lettered-keys gauge is a global property of the workqueue (one
      # shared bucket), but every dispatcher instance/revision publishes its own
      # copy under a distinct instance/revision label. REDUCE_NONE would evaluate
      # each of those as a separate time series and therefore a separate incident,
      # so every rollout or autoscale event closes the old series ("returned to
      # normal") and opens a fresh one — a stuck DLQ then flaps open/closed
      # indefinitely. Collapse all series for the dispatcher into one by taking the
      # max across them, grouped by service_name, so there is exactly one incident
      # per workqueue regardless of how many instances/revisions report.
      aggregations {
        alignment_period     = "60s"
        cross_series_reducer = "REDUCE_MAX"
        per_series_aligner   = "ALIGN_MAX"
        group_by_fields      = ["metric.label.service_name"]
      }

      trigger {
        count = 1
      }
    }
  }

  documentation {
    subject = "Workqueue ${local.name} has dead-lettered keys"

    content = join("\n\n", compact([
      var.dead_letter_alert_documentation,
      <<-EOT
      The `${local.name}` workqueue is holding at least ${local.dead_letter_alert_min_keys} dead-lettered ${local.dead_letter_alert_min_keys == 1 ? "key" : "keys"}, reported by `${local.dead_letter_alert_service_name}`.

      A key is dead-lettered after `max-retry` failed reconciliations, or at once on a `DeadLetterError`. The workqueue retries it when the key is enqueued again or the reenqueue job runs. The alert stays open while keys remain, so the failure may be old.

      ## Troubleshooting

      1. List the [dead-lettered keys](${local.dead_letter_urls.bucket}). Each object is named after its key, and its `failed-time` metadata records when it was dead-lettered.
      2. Search the [reconciler error logs](${local.dead_letter_urls.error_logs}) for the key. The last failure is the one that matters.
      3. Once the cause is fixed or has passed, execute the [`${module.reenqueue[0].name}` job](${local.dead_letter_urls.reenqueue}). It requeues every dead-lettered key with a fresh attempt counter.
      4. A key that fails again fires this alert again. Then check for a bug, a permanently invalid key, or a reconciler that treats a transient failure as permanent.
      EOT
    ]))

    links {
      display_name = "Dead-lettered keys in GCS"
      url          = local.dead_letter_urls.bucket
    }

    links {
      display_name = "Reconciler error logs"
      url          = local.dead_letter_urls.error_logs
    }

    links {
      display_name = "Reenqueue job"
      url          = local.dead_letter_urls.reenqueue
    }
  }

  notification_channels = local.notification_channels
}
