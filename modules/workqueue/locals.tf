terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.7.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = ">= 8.7.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.9.1"
    }
  }
}

locals {
  sa_prefix = "${var.name}-"

  default_labels = {
    basename(abspath(path.module)) = var.name
    terraform-module               = basename(abspath(path.module))
  }

  squad_label = {
    squad = var.team
  }
  merged_labels = merge(local.default_labels, local.squad_label, var.labels)

  name                        = var.name
  project_id                  = var.project_id
  regions                     = var.regions
  team                        = var.team
  product                     = var.product
  notification_channels       = var.notification_channels
  deletion_protection         = var.deletion_protection
  multi_regional_location     = var.multi_regional_location
  bucket_location             = coalesce(var.bucket_location, var.multi_regional_location)
  concurrent_work             = var.concurrent-work
  regional_concurrent_work    = var.regional-concurrent-work != null ? var.regional-concurrent-work : ceil(var.concurrent-work / length(var.regions))
  candidate_window_factor     = var.candidate-window-factor
  max_retry                   = var.max-retry
  enable_dead_letter_alerting = var.enable_dead_letter_alerting
  dead_letter_alert_threshold = var.dead_letter_alert_threshold
  dead_letter_alert_duration  = var.dead_letter_alert_duration
  receiver_ingress            = var.receiver_ingress
  error_event_ingress         = var.error_event_ingress
  reconciler_service_name     = var.reconciler-service.name
  // service_label_name is the default service label on the bucket and change
  // topics. It reads the input directly, so it adds no dependency edges.
  service_label_name = var.reconciler-service.name
  cpu_idle           = var.cpu_idle

  // The service-level cap also limits instances across revisions during a

  // rollout, which Cloud Run may briefly exceed. Null leaves the per-revision

  // default and omits the service-level cap, which keeps any value already

  // deployed.
  dispatcher_scaling = {
    max_instances         = var.dispatcher_max_instances
    service_max_instances = var.dispatcher_max_instances
  }

  receiver_service_name   = "${var.name}-rcv"
  dispatcher_service_name = "${var.name}-dsp"
  reenqueue_job_name      = "${var.name}-req"

  // dead_letter_alert_service_name is the service_name label the dead-letter
  // alert filters on. The workqueue gauges are labeled with the identity of
  // whatever Cloud Run resource hosts the dispatcher: here that is always the
  // standalone dispatcher service. The regional-go-reconciler wrapper redefines
  // this for "long" mode, where the dispatcher runs inside the reconciler Job
  // and the gauges carry the job's name instead.
  dead_letter_alert_service_name = local.dispatcher_service_name

  dispatcher_batch_size = var.batch-size != null ? var.batch-size : ceil(var.concurrent-work / length(var.regions))
  reenqueue_region      = coalesce(var.primary-region, keys(var.regions)[0])

  // dispatcher_sa_email is the identity that calls the reconciler and error broker.
  // In standalone mode this is the dispatcher's dedicated SA. Modules that run
  // the dispatcher as their own service account override this.
  dispatcher_sa_email = google_service_account.dispatcher[0].email

  // dispatcher_network_tags are the network tags on the dispatcher service's
  // direct VPC egress. The standalone dispatcher runs as its own account and
  // is untagged. Modules that run it as a tagged account override this.
  dispatcher_network_tags = null

  // dedicated_dispatcher_sa controls whether the dispatcher gets its own
  // service account. Modules that run the dispatcher as their own account
  // turn it off.
  dedicated_dispatcher_sa = true

  // dispatcher_observability_iam is whether the dispatcher service grants its
  // account the observability roles.
  dispatcher_observability_iam = var.enable_observability_iam

  // additional_bucket_members are extra IAM members granted objectUser on the
  // workqueue bucket, alongside the receiver and dispatcher. Inline deployments
  // set this to their service account, which is the identity their dispatcher
  // runs as -- so it needs the same object access rather than more.
  additional_bucket_members = []

  // queue_reader_members are IAM members granted roles/storage.objectViewer on
  // the workqueue bucket, so a producer can read the queue's depth without also
  // being able to delete from it.
  queue_reader_members = var.queue_readers

  // dlq_operator_members are IAM members granted roles/storage.objectAdmin for
  // dead-letter queue operations. Inline deployments override this via var.dlq_operators.
  dlq_operator_members = []

  // reenqueue_invokers are IAM members granted roles/run.invoker on the reenqueue
  // job. The regional-go-reconciler wrapper overrides this via var.reenqueue_invokers.
  reenqueue_invokers = []

  // reenqueue_schedule/reenqueue_paused control the dead-letter reenqueue cron.
  // The bare workqueue keeps the historical manual-only behavior: paused, with a
  // placeholder schedule that never fires. The regional-go-reconciler wrapper
  // overrides these via var.reenqueue_schedule to opt into periodic auto-drain.
  reenqueue_schedule = "0 0 * * *"
  reenqueue_paused   = true
  # Bare queues leave existing scheduler pauses unmanaged. The regional
  # reconciler supplies its explicit pause control to the shared dispatcher.
  dispatcher_paused = null

  // workqueue_enabled controls whether this module's workqueue resources
  // (bucket, receiver, dispatcher, reenqueue, alerts) are created.  The
  // regional-go-reconciler wrapper sets this false when shards > 1 delegates
  // the workqueue to hyperqueue instances instead.
  workqueue_enabled = true

  // dispatcher_change_trigger_enabled controls whether the PubSub object-change
  // subscription and its supporting resources are created.  Set to false in
  // "long" mode where a cron-driven job replaces the event-triggered service.
  dispatcher_change_trigger_enabled = true

  // dispatcher_cron_enabled controls whether the HTTP-based cron trigger that
  // calls the dispatcher service is created.  Set to false in "long" mode.
  dispatcher_cron_enabled = true

  // dispatcher_calls_target_enabled controls whether the dispatcher is granted
  // run.invoker on the reconciler Cloud Run Service.  Set to false in "long"
  // mode where the reconciler is a Job, not a Service.
  dispatcher_calls_target_enabled = true

  // dispatcher_service_enabled controls whether the standalone dispatcher
  // Cloud Run Service is created.  Set to false in "long" mode where the
  // dispatcher runs as a container inside a Cloud Run Job instead.
  dispatcher_service_enabled = true
}
