/*
Copyright 2026 Chainguard, Inc.
SPDX-License-Identifier: Apache-2.0
*/

output "receiver" {
  description = "The workqueue receiver object for connecting triggers. When sharded, this is the hyperqueue router."
  depends_on  = [module.receiver-service, module.workqueue-sharded]
  value = var.shards > 1 ? module.workqueue-sharded[0].receiver : {
    name = local.receiver_service_name
  }
}

output "dispatcher_service_account" {
  description = "The email the dispatcher runs as: the module's own dispatcher account with var.dedicated_dispatcher_service_account, else var.service_account. Null when sharded, since each shard's dispatcher then runs as an account of its own and no single email names them. A caller that keeps the dispatcher off var.service_account's grants can refuse to apply when this equals var.service_account."
  value       = var.shards > 1 ? null : local.dispatcher_sa_email
}

output "dedicated_dispatcher" {
  description = "Whether every dispatcher runs as an account other than var.service_account: the module's own with var.dedicated_dispatcher_service_account, or, when sharded, each shard's own. False in long mode, where the reconciler job runs the dispatcher, and in short mode without the opt-in. Known at plan, unlike an account's email on a first apply, so a caller can refuse a plan that runs a dispatcher as var.service_account."
  value       = var.shards > 1 || local.dedicated_dispatcher_sa
}

output "dispatch_paused" {
  description = "Configured pause state for automatic workqueue dispatch. Already-running reconciles and manual invocations can finish."
  value       = local.dispatcher_paused
}

output "dispatch_batch_size" {
  description = "Resolved per-pass batch size and, in long mode, per-execution concurrency limit."
  value       = local.dispatcher_batch_size
}

output "reconciler-uris" {
  description = "The URIs of the reconciler service by region (short mode only)."
  value       = var.mode == "short" ? module.reconciler[0].uris : {}
}

output "reconciler_scaling" {
  description = "Rendered revision and service instance limits by region in short mode; empty in long mode."
  value       = var.mode == "short" ? module.reconciler[0].scaling : {}
}

output "receiver-uris" {
  description = "The URIs of the workqueue receiver service by region. When sharded, these are the hyperqueue router's URIs."
  value = tomap(one(concat(
    module.receiver-service[*].uris,
    module.workqueue-sharded[*].uris,
  )))
}

output "queue_name" {
  description = "The name the workqueue receiver serves QueueService under, the module's name with -wq appended. Null when sharded, since the hyperqueue router doesn't serve QueueService."
  value       = var.shards > 1 ? null : local.name
}

output "bucket" {
  description = "The name of the GCS bucket backing the workqueue (null when sharded; each shard manages its own bucket)."
  value       = var.shards > 1 ? null : google_storage_bucket.global-workqueue[0].name
}

output "access_policy" {
  description = "Receiver access policy and dispatcher and reenqueue invocation grants for the inline workqueue. Null when sharded. Excludes inherited and out-of-band IAM grants."
  value = local.workqueue_enabled ? {
    receiver = module.receiver-service[0].access_policy
    dispatcher = {
      for region, authorization in module.dispatcher-calls-target : region => authorization.invocation_grant
    }
    reenqueue = module.reenqueue[0].invocation_grants
  } : null
}

// Shaped for the workqueue module's reconciler-service input, so a caller
// attaching a second workqueue to this reconciler -- a priority lane, say --
// can order its roles/run.invoker grant after the service exists by passing
// this through, rather than by writing depends_on = [module.<this>].
//
// The distinction is the point. depends_on against a module makes every
// resource in the caller's queue depend on every resource in this one, and
// apply records that breadth in each resource's state dependencies, where it
// outlives the config that wrote it; a later plan with a destroy on one side
// and a replacement on the other turns those recorded edges into a graph
// cycle. The value below carries a narrow edge instead: in short mode
// local.reconciler_service_name is read off module.reconciler's output rather
// than rebuilt as a string, for exactly this reason.
//
// In long mode the reconciler is a Job rather than a Service, the name is a
// literal with no edge behind it, and there is no service to grant on. A
// caller attaching a workqueue there is already past what this can order.
output "reconciler-service" {
  description = "The reconciler that workqueue dispatchers deliver to, shaped for the workqueue module's reconciler-service input. In short mode the value depends on the reconciler Cloud Run service; in long mode the reconciler is a Job and the name is a literal."
  value = {
    name = local.reconciler_service_name
  }
}

output "runtime_tag_bindings" {
  description = "Cloud Run tag bindings for the reconciler and inline workqueue runtimes, keyed by role then region/tag key."
  value = {
    reconciler = var.mode == "short" ? module.reconciler[0].tag_bindings : module.reconciler-job[0].tag_bindings
    receiver   = merge(module.receiver-service[*].tag_bindings...)
    dispatcher = merge(module.dispatcher-service[*].tag_bindings...)
    reenqueue  = merge(module.reenqueue[*].tag_bindings...)
  }
}

output "reenqueue_job" {
  description = "The name and region of the Cloud Run job that requeues dead-lettered keys. Null when sharded."
  value = local.workqueue_enabled ? {
    name   = module.reenqueue[0].name
    region = local.reenqueue_region
  } : null
}

output "reconciler_invocation_grants" {
  description = "In long mode, the run.invoker binding on the reconciler Cloud Run Job, keyed by region: its invoker service account plus reconciler_invokers. Empty in short mode."
  value       = var.mode == "long" ? module.reconciler-job[0].invocation_grants : {}
}

output "vpc_egress" {
  description = "Per region, the VPC egress setting and network tags of each Cloud Run resource this module runs, read from the planned resources: the reconciler (the service in short mode, the job in long mode), the workqueue dispatcher service (null unless short mode with one shard) and the receiver (null when sharded)."
  value = {
    reconciler = var.mode == "short" ? {
      for region, policy in coalesce(module.reconciler[0].access_policy, {}) : region => {
        egress       = policy.egress
        network_tags = try(module.reconciler[0].network_tags[region], null)
      }
      } : {
      for region, policy in coalesce(module.reconciler-job[0].execution_policy, {}) : region => {
        egress       = policy.egress
        network_tags = try(module.reconciler-job[0].network_tags[region], null)
      }
    }
    dispatcher = local.dispatcher_service_enabled ? {
      for region, policy in coalesce(module.dispatcher-service[0].access_policy, {}) : region => {
        egress       = policy.egress
        network_tags = try(module.dispatcher-service[0].network_tags[region], null)
      }
    } : null
    receiver = local.workqueue_enabled ? {
      for region, policy in coalesce(module.receiver-service[0].access_policy, {}) : region => {
        egress       = policy.egress
        network_tags = try(module.receiver-service[0].network_tags[region], null)
      }
    } : null
  }
}
