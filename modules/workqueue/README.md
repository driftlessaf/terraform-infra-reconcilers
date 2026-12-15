# `workqueue`

This module provisions a regionalized workqueue abstraction over Google Cloud
Storage that implements a Kubernetes-like workqueue abstraction for processing
work with concurrency control, in an otherwise stateless fashion (using Google
Cloud Run).

Keys are put into the queue and processed from the queue using a symmetrical
GRPC service definition under `./pkg/workqueue/workqueue.proto`.  This module
takes the name of a service implementing this proto service, and exposes the
name of a service into which work can be enqueued.

```hcl
module "workqueue" {
  source  = "driftlessaf/reconcilers/infra//modules/workqueue"

  project_id = var.project_id
  name       = "${var.name}-workqueue"
  regions    = var.regions

  // The number of keys to process concurrently.
  concurrent-work = 10

  // Maximum number of retry attempts before a task is moved to the dead letter queue
  // Default is 20. Set to 0 for unlimited retries.
  max-retry = 5

  // Optional durable warning when eligible work waits too long to be claimed.
  // Default is 0s (disabled).
  scheduled_wait_warning_threshold = "30m"

  // Optionally disable DLQ alerting while phasing in a queue
  enable_dead_letter_alerting = true

  // It is recommended that folks use a "global" scoped workqueue to get the
  // most accurate deduplication and concurrency control.  The "regional" scope
  // offers regionalized deduplication and concurrency control, but cannot
  // guarantee that receivers and dispatchers in other regions will not process
  // the same key concurrently or redundantly.
  scope = "global"

  // The name of a service that implements the workqueue GRPC service above.
  reconciler-service = {
    name = "foo"
  }

  notification_channels = var.notification_channels
}

// Authorize the bar service to queue keys in our workqueue.
module "bar-queues-keys" {
  for_each = var.regions

  source  = "chainguard-dev/common/infra//modules/authorize-private-service"

  project_id = var.project_id
  region     = each.key
  name       = module.workqueue.receiver.name

  service-account = google_service_account.fanout.email
}

// Stand up the bar service in each of our regions.
module "bar-service" {
  source  = "chainguard-dev/common/infra//modules/regional-go-service"
  ...
      regional-env = [{
        name  = "WORKQUEUE_SERVICE"
        value = { for k, v in module.bar-queues-keys : k => v.uri }
      }]
  ...
}
```

Then the "bar" service initializes a client for the workqueue GRPC service
pointing at `WORKQUEUE_SERVICE` with Cloud Run authentication (see the
`workqueue.NewWorkqueueClient` helper), and queues keys, e.g.

```go
	// Set up the client
	client, err := workqueue.NewWorkqueueClient(ctx, os.Getenv("WORKQUEUE_SERVICE"))
	if err != nil {
		log.Panicf("failed to create client: %v", err)
	}
	defer client.Close()

	// Process a key!
	if _, err := client.Process(ctx, &workqueue.ProcessRequest{
		Key: key,
	}); err != nil {
		log.Panicf("failed to process key: %v", err)
	}
```

## Dashboard

A separate dashboard module is available for monitoring your workqueue. The dashboard provides comprehensive visibility into queue metrics, processing latency, retry patterns, and system health.

```hcl
// Deploy the workqueue dashboard separately
module "workqueue-dashboard" {
  source  = "driftlessaf/reconcilers/infra//modules/dashboard/workqueue"

  // Pass the same configuration used for the workqueue
  name            = var.name
  max_retry       = var.max-retry
  concurrent_work = var.concurrent-work
  scope           = var.scope

  // Optional: Add alert policy IDs
  alerts = {
    "high-retry-alert" = google_monitoring_alert_policy.high_retry.id
  }
}
```

The dashboard includes:
- Queue state visualization (work in progress, queued, added)
- Processing and wait latency metrics
- Retry analytics and completion patterns
- Dead letter queue monitoring (when max-retry is configured)
- Service logs for receiver and dispatcher

See [`modules/dashboard/workqueue`](../dashboard/workqueue/) for more details.

## Maximum Retry and Dead Letter Queue

The workqueue system supports a maximum retry limit for tasks through the `max-retry` variable. When a task fails and gets requeued, the system tracks the number of attempts. Once the maximum retry limit is reached, the task is moved to a dead letter queue instead of being requeued.

- The default is `max-retry = 20`
- Setting `max-retry = 0` means unlimited retries
- Setting `max-retry = 5` will move a task to the dead letter queue after 5 failed attempts
- Setting `enable_dead_letter_alerting = false` temporarily suppresses the DLQ alert while you phase in a queue

An enqueue of a key that is waiting out a failure counts as new input: it ends the wait and starts the key's attempts again. A key that something enqueues more often than its backoff lasts, such as a frequent resync, therefore does not reach `max-retry`; one enqueued less often still does. Set `backoff_floor = true` to keep a failed key's wait and attempt count through such an enqueue. Consecutive failed reconciliations then count toward `max-retry` and the key is dead-lettered at that failure, and new input for a key in a failure backoff is worked when that backoff ends. The option covers a failed reconciliation only. A requeue the reconciler asks for sets the attempts back to 0 and waits without this floor unless the reconciler asks for one of its own. An attempt interrupted when the dispatcher stops also waits without it. An enqueue during either wait starts the attempts again. The scheduled wait after failure n is 30 seconds doubled n-1 times, capped at 10 minutes (reached at the sixth failure), plus up to half as much again as jitter. These are scheduled waits only: dispatch and execution time come on top. A dead letter does not stop a later enqueue of the same key from being worked, so `max-retry` bounds one run of failures. The dead-letter alert fires above `dead_letter_alert_threshold`, so a queue that should alert on one dead-lettered key sets it to 0. With the option off (the default) the dispatcher's environment is unchanged.

Tasks in the dead letter queue are stored with their original metadata plus:
- A timestamp in the key name to prevent collisions
- A `failed-time` metadata field indicating when the task was moved to the dead letter queue

Dead-lettered tasks can be inspected using standard GCS tools. They are stored in the workqueue bucket under the `dead-letter/` prefix.

```hcl
module "workqueue" {
  source  = "driftlessaf/reconcilers/infra//modules/workqueue"

  # ... other configuration ...

  // Maximum retry limit (5 attempts before moving to dead letter queue)
  max-retry = 5

  // Optional: disable DLQ alerting during phased rollout
  enable_dead_letter_alerting = false
}
```

### Reenqueuing Dead-Lettered Keys

A Cloud Run Job is automatically created for each workqueue to reenqueue dead-lettered keys. This is useful after deploying a fix for an issue that caused keys to fail repeatedly.

To run the reenqueue job:

```bash
gcloud run jobs execute <workqueue-name>-req-cron --region <region>
```

The job will:
1. Enumerate all dead-lettered keys in the workqueue
2. Re-queue each key that is neither queued nor in progress, with a fresh attempt counter (preserving the original priority)
3. When the requeued key succeeds, the dead-letter entry is automatically cleaned up

#### Limiting what the job requeues

With none of these set, the job requeues every dead-lettered key as described
above. The reenqueue command reads them from its environment; each one is
optional and off when unset. This module's own job does not pass them yet: a
caller that runs the command in a job of its own sets them there.

| Variable | Effect |
|----------|--------|
| `REENQUEUE_MIN_ATTEMPTS` | Requeue only dead letters with at least this many attempts. Set it to the queue's `max-retry` to leave a key that was dead-lettered without using its retries to a person. |
| `REENQUEUE_MAX_REQUEUES` | Requeue a key at most this many times before it completes. |
| `REENQUEUE_COOLOFF` | Wait this long after a key was dead-lettered (a duration such as `1h`). With `REENQUEUE_MAX_REQUEUES` set, the wait doubles for each requeue the key has already spent. Without it no requeue is counted, so the wait stays the same and a key that keeps failing is requeued after every wait. |
| `REENQUEUE_MAX_AGE` | Leave dead letters older than this alone (a duration such as `168h`). |
| `REENQUEUE_MAX_PER_RUN` | Queue at most this many keys in one run. |

`REENQUEUE_MAX_REQUEUES` keeps its count in the queue bucket, in an empty
object `requeue-ledger/<key>` with the count in its `requeues` metadata. The
job writes the count before it queues the key, so a run that stops between the
two has spent that requeue. A run deletes the count of a key it finds with no
dead-letter entry, which is a key that completed, and a later dead letter of
that key starts again from zero. A key that completes and is dead-lettered
again before any run sees it without a dead-letter entry keeps its count, so
it gets fewer requeues, never more. Anything that lists the whole bucket sees these
objects beside `queued/`, `in-progress/` and `dead-letter/`. The
[`requeueledger`](./requeueledger) package holds the count and the checks for
other requeuers of the same queue.

The job logs one line for each dead-lettered key: whether it was requeued,
skipped or failed, with its attempts, the requeues recorded for it and the
reason.

## Bucket IAM is additive

Every grant this module makes on the queue bucket is a
`google_storage_bucket_iam_member`, never a `google_storage_bucket_iam_binding`.
A binding owns the complete member list for its role, so a binding here would
remove anyone your own configuration grants that same role and then reverse
your grant on every apply. You are free to add your own members on the bucket
for any role, including the ones below.

There was one binding, on `roles/storage.admin`, and it is gone. It duplicated
access the additive `objectUser` grants cover, so nothing this module grants
depends on it.

It was removed in stages. For one release it stayed behind a
`retain_bucket_admin_binding` variable, defaulting first to keeping it and then
to dropping it, so deployments could take the reduction and be watched one at a
time — on idle and loaded queues, on a sharded deployment across all of its
shards, and in production. The binding and the variable are now both deleted.

If you are upgrading across that span and your deployment has not yet applied
the `objectUser` grants, apply an intermediate version with
`retain_bucket_admin_binding = true` first. The binding's destroy is not ordered
after the members' create, so taking both in one apply leaves a brief window
with no access. There is no override in this version.

## Read-only access for producers

A producer that decides whether to enqueue more needs to read the queue's depth,
which means `storage.objects.list` on the bucket. The two other grants onto it
— `roles/storage.objectUser` for the receiver and dispatcher, `roles/storage.objectAdmin`
for DLQ operators — both grant delete, so without a third a caller would take the
right to remove keys from `queued/`, `in-progress/` and `dead-letter/` in exchange
for a count.

`queue_readers` grants `roles/storage.objectViewer` and nothing else.

```hcl
module "workqueue" {
  source = "driftlessaf/reconcilers/infra//modules/workqueue"
  // ...

  // The backfill producer reads the depth to pace itself; it never writes here.
  queue_readers = ["serviceAccount:${google_service_account.backfill.email}"]
}
```

The Go side is `gcs.QueuedDepth`, which counts under `queued/` up to a limit —
see the Producer backpressure section of `gcs/README.md`. Note it counts ONE
bucket: a sharded queue gives each shard its own, so a producer in front of
`hyperqueue` needs a reader on each and has to sum them.

## Queue API

Besides `WorkqueueService` (`Process` and `GetKeyState`), the receiver serves
`QueueService` from `chainguard.dev/driftlessaf/workqueue`: `Enqueue`, which
merges like `Process` and takes a not-before floor, and `ListKeys`, which pages
through keys as `GetKeyState` reports them. Every request names its queue, the
`queue_name` output, and the receiver refuses requests for any other. Producers
use `Enqueue`. `Process` on the receiver stays for today's callers until they
move.

`receiver-uris` maps each region to its receiver's URL, for callers' own
configuration. Callers need `roles/run.invoker` on the receiver, as for
`Process`. A sharded queue's `hyperqueue` router doesn't serve `QueueService`.

`QueueService` has no read-only grant: `roles/run.invoker` also allows
`Enqueue`, which can raise a queued key's priority and floor its not-before up
to `workqueue.MaximumRequeueFloor` (an hour by default) ahead. The cap is per
call, so an invoker that keeps sending floors can keep a key from running. Grant
invoker only to producers you trust with that. A caller that only reads the
queue's depth keeps using `queue_readers` and `gcs.QueuedDepth`, which is also
the call to poll for backpressure.

<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
| ---- | ------- |
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.9 |
| <a name="requirement_google"></a> [google](#requirement\_google) | >= 8.7.0 |
| <a name="requirement_google-beta"></a> [google-beta](#requirement\_google-beta) | >= 8.7.0 |
| <a name="requirement_random"></a> [random](#requirement\_random) | >= 3.9.1 |

## Providers

| Name | Version |
| ---- | ------- |
| <a name="provider_google"></a> [google](#provider\_google) | >= 8.7.0 |
| <a name="provider_google-beta"></a> [google-beta](#provider\_google-beta) | >= 8.7.0 |
| <a name="provider_random"></a> [random](#provider\_random) | >= 3.9.1 |

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_change-trigger-calls-dispatcher"></a> [change-trigger-calls-dispatcher](#module\_change-trigger-calls-dispatcher) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_cron-trigger-calls-dispatcher"></a> [cron-trigger-calls-dispatcher](#module\_cron-trigger-calls-dispatcher) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_dispatcher-calls-error-broker"></a> [dispatcher-calls-error-broker](#module\_dispatcher-calls-error-broker) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_dispatcher-calls-target"></a> [dispatcher-calls-target](#module\_dispatcher-calls-target) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_dispatcher-service"></a> [dispatcher-service](#module\_dispatcher-service) | ../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_receiver-service"></a> [receiver-service](#module\_receiver-service) | ../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_reenqueue"></a> [reenqueue](#module\_reenqueue) | ../../../../public/terraform-infra-common/modules/cron | n/a |

## Resources

| Name | Type |
| ---- | ---- |
| [google-beta_google_project_service_identity.pubsub](https://registry.terraform.io/providers/hashicorp/google-beta/latest/docs/resources/google_project_service_identity) | resource |
| [google_cloud_scheduler_job.cron](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/cloud_scheduler_job) | resource |
| [google_monitoring_alert_policy.dead_letter_queue](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/monitoring_alert_policy) | resource |
| [google_pubsub_subscription.global-this](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/pubsub_subscription) | resource |
| [google_pubsub_topic.global-object-change-notifications](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/pubsub_topic) | resource |
| [google_pubsub_topic_iam_binding.global-gcs-publishes-to-topic](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/pubsub_topic_iam_binding) | resource |
| [google_service_account.change-trigger](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |
| [google_service_account.cron-trigger](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |
| [google_service_account.dispatcher](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |
| [google_service_account.receiver](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |
| [google_service_account.reenqueue](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |
| [google_service_account_iam_binding.allow-pubsub-to-mint-tokens](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account_iam_binding) | resource |
| [google_storage_bucket.global-workqueue](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket) | resource |
| [google_storage_bucket_iam_member.dispatcher-dispatch-control-reader](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.dlq-operators](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.queue-readers](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.queue-writers](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.reenqueue-bucket-access](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.reenqueue-dispatch-control-reader](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_notification.global-lease-release-notifications](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_notification) | resource |
| [google_storage_notification.global-object-change-notifications](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_notification) | resource |
| [google_tags_location_tag_binding.global_workqueue_bucket](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/tags_location_tag_binding) | resource |
| [google_tags_tag_binding.global_object_change_topic](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/tags_tag_binding) | resource |
| [google_tags_tag_binding.global_subscription](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/tags_tag_binding) | resource |
| [random_string.bucket_suffix](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [random_string.change-trigger](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [random_string.cron-trigger](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [random_string.dispatcher](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [random_string.receiver](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [random_string.reenqueue](https://registry.terraform.io/providers/hashicorp/random/latest/docs/resources/string) | resource |
| [google_project.resource_manager_tags](https://registry.terraform.io/providers/hashicorp/google/latest/docs/data-sources/project) | data source |
| [google_storage_project_service_account.gcs_account](https://registry.terraform.io/providers/hashicorp/google/latest/docs/data-sources/storage_project_service_account) | data source |

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_backoff_floor"></a> [backoff\_floor](#input\_backoff\_floor) | Whether a key that failed keeps its backoff and its attempt count when it is enqueued again during that backoff. Off (the default), such an enqueue is new input: it cuts the wait short and starts the attempts again, so a key that is enqueued more often than its backoff lasts does not reach max-retry. On, consecutive failed reconciliations count toward max-retry through such enqueues, and new input for a key in a failure backoff waits for that backoff. It covers a failed reconciliation only: a requeue the reconciler asks for sets the attempts back to 0 and, like an attempt interrupted when the dispatcher stops, waits without this floor, so an enqueue during that wait starts the attempts again. | `bool` | `false` | no |
| <a name="input_batch-size"></a> [batch-size](#input\_batch-size) | Optional cap on how much work to launch per dispatcher pass. Defaults to ceil(concurrent-work / number of regions) when unset. | `number` | `null` | no |
| <a name="input_bucket_location"></a> [bucket\_location](#input\_bucket\_location) | Optional Cloud Storage location for the workqueue bucket, either a region (for example 'us-central1') or a multi-region ('US', 'EU', 'ASIA'). When null, the bucket uses multi\_regional\_location. WARNING: changing the location of an existing queue replaces the bucket (force\_destroy is true), which discards every queued, in-progress and dead-letter object. Only set it on a new queue or after draining the queue. | `string` | `null` | no |
| <a name="input_candidate-window-factor"></a> [candidate-window-factor](#input\_candidate-window-factor) | How far each dispatch pass shuffles its candidates, as a multiple of the keys that pass can launch (window = factor x launch slots). Any whole number is valid, there are no special steps. 0 disables the shuffle: every dispatcher takes the head of the queue, so dispatchers sharing a queue race for the same keys and lose most contested claims. Raising it spreads dispatchers over more keys, lowering lost claims, at the cost of how long a key can sit unpicked (up to the factor in passes when only one dispatcher is running). Measured with three dispatchers, lost-claim share of the slowest: 16 -> 11.2%, 24 -> 8.0%, 32 -> 6.5%, 48 -> 4.2%, 64 -> 3.4%. 48 is the smallest that keeps the slowest dispatcher under 5% and is the library default (dispatcher.DefaultCandidateWindowFactor); the module defaults to 0 so spreading is opt-in per environment. Go lower only if pick latency matters more than contention, higher only if loss is still high with more dispatchers. Above about 96 the window reaches the enumeration limit and larger values change nothing, so the input is capped at 128. | `number` | `0` | no |
| <a name="input_concurrent-work"></a> [concurrent-work](#input\_concurrent-work) | The amount of concurrent work to dispatch at a given time. | `number` | n/a | yes |
| <a name="input_cpu_idle"></a> [cpu\_idle](#input\_cpu\_idle) | Set to false for a region in order to use instance-based billing. Defaults to true. | `map(map(bool))` | <pre>{<br/>  "dispatcher": {},<br/>  "receiver": {}<br/>}</pre> | no |
| <a name="input_dead_letter_alert_documentation"></a> [dead\_letter\_alert\_documentation](#input\_dead\_letter\_alert\_documentation) | Service-specific recovery guidance prepended to the dead-letter alert documentation. Include a runbook link and any precautions to take before reenqueueing keys. | `string` | `""` | no |
| <a name="input_dead_letter_alert_duration"></a> [dead\_letter\_alert\_duration](#input\_dead\_letter\_alert\_duration) | How long the dead-lettered keys count must stay above the threshold before the alert fires (e.g. '0s', '600s'). | `string` | `"0s"` | no |
| <a name="input_dead_letter_alert_renotify_interval"></a> [dead\_letter\_alert\_renotify\_interval](#input\_dead\_letter\_alert\_renotify\_interval) | How often the dead-letter alert notifies its channels again while it stays open, in seconds from '1800s' to '86400s'. Null sends no reminders. | `string` | `null` | no |
| <a name="input_dead_letter_alert_threshold"></a> [dead\_letter\_alert\_threshold](#input\_dead\_letter\_alert\_threshold) | Number of dead-lettered keys above which the alert fires. Set it to 0 to alert on a single key. | `number` | `1` | no |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Whether to enable delete protection for the service. | `bool` | `true` | no |
| <a name="input_dispatch_control"></a> [dispatch\_control](#input\_dispatch\_control) | Optional schema-1 GCS runtime control for dispatcher passes and dead-letter reenqueue. The module grants dedicated dispatcher and reenqueue identities objectViewer on the control bucket; the caller grants its existing shared dispatcher identity the same read-only access. Null leaves existing behavior unchanged. Shadow observes without holding; enforce refuses off, missing or unreadable records. | <pre>object({<br/>    bucket = string<br/>    name   = string<br/>    mode   = optional(string, "enforce")<br/>  })</pre> | `null` | no |
| <a name="input_dispatch_period"></a> [dispatch\_period](#input\_dispatch\_period) | Short mode only. Minimum spacing between dispatch passes each dispatcher instance admits, as a Go duration. Passes may overlap, and a pass with free slots lists the whole queued prefix, so a longer period bounds how many full listings a deep queue starts. Triggers inside the period are acknowledged and dropped. | `string` | `"1s"` | no |
| <a name="input_dispatcher_max_instances"></a> [dispatcher\_max\_instances](#input\_dispatcher\_max\_instances) | Optional cap on dispatcher service instances in each region, applied to each revision and to the service across revisions. Short mode only. Each instance admits its own dispatch passes, and every admitted pass with free slots lists the whole queued prefix, so a deep queue costs one full listing per admitted pass on every instance. Cloud Run may briefly exceed the cap. Unset leaves the regional-go-service defaults on a dispatcher that was never capped; to remove a cap, set 100, because unsetting it keeps the deployed service-level cap. | `number` | `null` | no |
| <a name="input_enable_dead_letter_alerting"></a> [enable\_dead\_letter\_alerting](#input\_enable\_dead\_letter\_alerting) | Whether to enable alerting for dead-lettered keys. | `bool` | `true` | no |
| <a name="input_enable_observability_iam"></a> [enable\_observability\_iam](#input\_enable\_observability\_iam) | Whether the dispatcher service grants its service account the observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent) on the project. Set false only when the caller manages those grants for the dispatcher's service account itself; the standalone workqueue dispatcher runs as a dedicated service account, so the default true is correct there. | `bool` | `true` | no |
| <a name="input_error_event_ingress"></a> [error\_event\_ingress](#input\_error\_event\_ingress) | Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_labels"></a> [labels](#input\_labels) | Labels to apply to the workqueue resources. | `map(string)` | `{}` | no |
| <a name="input_max-retry"></a> [max-retry](#input\_max-retry) | The maximum number of retry attempts before a task is moved to the dead letter queue. Set this to 0 to have unlimited retries. | `number` | `20` | no |
| <a name="input_multi_regional_location"></a> [multi\_regional\_location](#input\_multi\_regional\_location) | The multi-regional location for the global workqueue bucket (e.g., 'US', 'EU', 'ASIA'). Only used when scope='global'. | `string` | `"US"` | no |
| <a name="input_name"></a> [name](#input\_name) | n/a | `string` | n/a | yes |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | List of notification channels to alert. | `list(string)` | n/a | yes |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_primary-region"></a> [primary-region](#input\_primary-region) | The primary region for single-homed resources like the reenqueue job. Defaults to the first region in the regions map. | `string` | `null` | no |
| <a name="input_product"></a> [product](#input\_product) | Product label to apply to the service. | `string` | `"unknown"` | no |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | n/a | `string` | n/a | yes |
| <a name="input_project_number"></a> [project\_number](#input\_project\_number) | Optional project number of project\_id, used to build tag binding parents. When<br/>set, the module does not read the google\_project data source. Pass it when a<br/>caller uses a module-level depends\_on, which would otherwise defer the data<br/>source to apply and force every tag binding to be replaced. Must be known at<br/>plan time (for example the number of an existing project read from a<br/>`google_project` data source with no `depends_on`); leave it unset when the<br/>project is created in the same apply. | `string` | `null` | no |
| <a name="input_queue_readers"></a> [queue\_readers](#input\_queue\_readers) | IAM members granted read-only access (roles/storage.objectViewer) to the<br/>workqueue bucket. For producers that read the queue's depth to decide whether<br/>to enqueue more — see gcs.QueuedDepth. The two other bindings onto this bucket<br/>both grant delete, which is more than a count needs. | `list(string)` | `[]` | no |
| <a name="input_receiver_ingress"></a> [receiver\_ingress](#input\_receiver\_ingress) | The ingress traffic setting for the workqueue receiver service. INGRESS\_TRAFFIC\_ALL allows callers outside the VPC (e.g. Cloud Run services without VPC egress) to enqueue work. | `string` | `"INGRESS_TRAFFIC_INTERNAL_ONLY"` | no |
| <a name="input_reconciler-service"></a> [reconciler-service](#input\_reconciler-service) | The name of the reconciler service that the workqueue will dispatch work to. | <pre>object({<br/>    name = string<br/>  })</pre> | n/a | yes |
| <a name="input_regional-concurrent-work"></a> [regional-concurrent-work](#input\_regional-concurrent-work) | Optional cap on concurrent work in each dispatcher region. Defaults to ceil(concurrent-work / number of regions) when unset. Must be a positive integer when set. The global concurrent-work cap also applies. | `number` | `null` | no |
| <a name="input_regional-connector"></a> [regional-connector](#input\_regional-connector) | Forwarded to the receiver and dispatcher services (regional-go-service) and the<br/>reenqueue job (cron). Optional per-region Serverless VPC Access connector,<br/>keyed by region name, as a fully qualified id<br/>projects/<project>/locations/<region>/connectors/<name>. A region present here<br/>egresses through the connector instead of direct VPC egress — either because<br/>Cloud NAT does not translate direct VPC egress from a Shared-VPC service<br/>project, or to amortize network-interface provisioning across instances<br/>instead of allocating one per instance/revision. Declared identically here and<br/>in regional-go-reconciler's variables.tf because dispatcher-service.tf,<br/>receiver.tf, and reenqueue.tf are shared files between the two modules. | `map(string)` | `{}` | no |
| <a name="input_regions"></a> [regions](#input\_regions) | A map from region names to a network and subnetwork.  A service will be created in each region configured to egress the specified traffic via the specified subnetwork. | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_scheduled_wait_warning_threshold"></a> [scheduled\_wait\_warning\_threshold](#input\_scheduled\_wait\_warning\_threshold) | Duration after which claiming an eligible GCS workqueue key emits a structured warning (for example, "1h"). Set to "0s" to disable. | `string` | `"0s"` | no |
| <a name="input_scope"></a> [scope](#input\_scope) | The scope of the workqueue. Must be 'global' for a single multi-regional workqueue. | `string` | `"global"` | no |
| <a name="input_team"></a> [team](#input\_team) | Team label to apply to resources (replaces deprecated 'squad'). | `string` | n/a | yes |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_backoff_floor"></a> [backoff\_floor](#output\_backoff\_floor) | Whether a failed key keeps its backoff and attempt count when it is enqueued again while it waits. |
| <a name="output_bucket"></a> [bucket](#output\_bucket) | The name of the GCS bucket backing the workqueue. |
| <a name="output_dead_letter_alert_condition"></a> [dead\_letter\_alert\_condition](#output\_dead\_letter\_alert\_condition) | The comparison and threshold of the dead-letter alert's condition, or null when the alert is not created. |
| <a name="output_dispatcher"></a> [dispatcher](#output\_dispatcher) | n/a |
| <a name="output_queue_name"></a> [queue\_name](#output\_queue\_name) | The name the receiver serves QueueService under. |
| <a name="output_receiver"></a> [receiver](#output\_receiver) | n/a |
| <a name="output_receiver-uris"></a> [receiver-uris](#output\_receiver-uris) | The URIs of the workqueue receiver service by region. |
| <a name="output_scheduled_wait_warning_threshold"></a> [scheduled\_wait\_warning\_threshold](#output\_scheduled\_wait\_warning\_threshold) | The threshold after which scheduled work emits a waiting warning. |
| <a name="output_tag_binding_parents"></a> [tag\_binding\_parents](#output\_tag\_binding\_parents) | The parent of every Pub/Sub tag binding, keyed by binding, region and tag key. |
<!-- END_TF_DOCS -->
