output "receiver" {
  depends_on = [module.receiver-service]
  value = {
    name = local.receiver_service_name
  }
}

output "receiver-uris" {
  description = "The URIs of the workqueue receiver service by region."
  value       = tomap(module.receiver-service[0].uris)
}

output "queue_name" {
  description = "The name the receiver serves QueueService under."
  value       = local.name
}

output "dispatcher" {
  depends_on = [module.dispatcher-service]
  value = {
    name = local.dispatcher_service_name
  }
}

output "scheduled_wait_warning_threshold" {
  description = "The threshold after which scheduled work emits a waiting warning."
  value       = var.scheduled_wait_warning_threshold
}

output "backoff_floor" {
  description = "Whether a failed key keeps its backoff and attempt count when it is enqueued again while it waits."
  value       = var.backoff_floor
}

output "tag_binding_parents" {
  description = "The parent of every Pub/Sub tag binding, keyed by binding, region and tag key."
  value = merge(
    { for k, b in google_tags_tag_binding.global_object_change_topic : "topic/${k}" => b.parent },
    { for k, b in google_tags_tag_binding.global_subscription : "subscription/${k}" => b.parent },
  )
}

output "bucket" {
  description = "The name of the GCS bucket backing the workqueue."
  value       = google_storage_bucket.global-workqueue[0].name
}

output "dead_letter_alert_condition" {
  description = "The comparison and threshold of the dead-letter alert's condition, or null when the alert is not created."
  value = one([
    for p in google_monitoring_alert_policy.dead_letter_queue : {
      comparison      = p.conditions[0].condition_threshold[0].comparison
      threshold_value = p.conditions[0].condition_threshold[0].threshold_value
    }
  ])
}
