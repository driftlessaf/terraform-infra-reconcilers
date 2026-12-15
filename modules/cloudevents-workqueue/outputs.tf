output "subscriber" {
  value = {
    uris            = module.subscriber.uris
    names           = module.subscriber.names
    locations       = module.subscriber.locations
    service_account = local.service_account
  }
}

output "subscriber_service_account" {
  description = "Subscriber service account for read grants on caller-owned state: service_account.email when set, otherwise the account the module creates."
  value       = local.service_account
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

  # Dropping a shared trigger without a dedicated one in its region would stop
  # delivery of that type there.
  precondition {
    condition = alltrue([
      for t in local.dropped_shared_triggers : can(var.extra_brokers[t.filter.type][t.region])
    ])
    error_message = "each drop_shared_types entry must have an extra_brokers topic in every region whose shared trigger it drops."
  }
}

output "trigger_prefixes" {
  description = "For each trigger key, the prefix filters passed to the trigger. Keys match trigger_targets."
  value = {
    for key, t in merge(local.shared_trigger_index, local.extra_trigger_index) : key => t.prefix
  }
}

output "dead_letter_alerts" {
  description = "For each trigger key, its dead-letter alert's display name and documentation, or null when alert_on_dead_letter is false."
  value       = { for key, t in module.trigger : key => t.dead_letter_alert }
}
