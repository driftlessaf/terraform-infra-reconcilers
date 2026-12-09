output "subscriber" {
  value = {
    uris            = module.subscriber.uris
    names           = module.subscriber.names
    locations       = module.subscriber.locations
    service_account = google_service_account.subscriber.email
  }
}

output "subscriber_service_account" {
  description = "Subscriber service account for read grants on caller-owned state."
  value       = google_service_account.subscriber.email
}

output "subscriber_deletion_protection" {
  description = "Configured deletion protection for the subscriber services."
  value       = var.deletion_protection
}

output "product_env" {
  description = "Rendered CHAINGUARD_PRODUCT for the subscriber, keyed by region."
  sensitive   = true
  value = { for region, containers in module.subscriber.containers : region => one(flatten([
    for container in containers : [for env in container.env : env.value if env.name == "CHAINGUARD_PRODUCT"]
  ])) }
}

output "tag_bindings" {
  description = "Subscriber Cloud Run tag binding parents, values and locations, keyed by region/tag key."
  value       = module.subscriber.tag_bindings
}

output "trigger_targets" {
  description = "For each trigger key, the broker region whose topic it subscribes to and the subscriber region it pushes to. They differ only for regions fanned in to fan_in_region."
  value = {
    for key, t in merge(local.shared_trigger_index, local.extra_trigger_index) :
    key => { region = t.region, target = t.target }
  }
}

output "dead_letter_alerts" {
  description = "For each trigger key, its dead-letter alert's display name and documentation, or null when alert_on_dead_letter is false."
  value       = { for key, t in module.trigger : key => t.dead_letter_alert }
}
