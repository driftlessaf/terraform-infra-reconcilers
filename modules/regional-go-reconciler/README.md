# Regional Go Reconciler Module

This module combines a workqueue with a regional Go service to create a complete reconciler setup. It stands up both the workqueue infrastructure (receiver and dispatcher) and a reconciler service that processes events from the workqueue.

## Usage

```hcl
module "my-reconciler" {
  source  = "driftlessaf/reconcilers/infra//modules/regional-go-reconciler"
  version = "~> 1.0"

  project_id = var.project_id
  name       = "my-reconciler"
  regions    = var.regions

  service_account = google_service_account.reconciler.email

  containers = {
    "reconciler" = {
      source = {
        working_dir = path.module
        importpath  = "./cmd/reconciler"
      }
      ports = [{
        container_port = 8080
      }]
    }
  }

  notification_channels = [var.notification_channel]
}
```

## Features

- **Integrated Workqueue**: Automatically sets up a workqueue with receiver and dispatcher services
- **Regional Deployment**: Deploys reconciler services in multiple regions with workqueue infrastructure
- **Flexible Configuration**: Supports both regional and global workqueue scopes
- **Built from Source**: Uses ko to build Go binaries directly from source
- **Monitoring**: Includes dashboards and metrics for both workqueue and service

## Architecture

The module creates:
1. A workqueue (using the `workqueue` module) with:
   - Receiver service (`${name}-rcv`) that accepts events
   - Dispatcher service (`${name}-dsp`) that processes the queue
   - GCS buckets for queue storage
   - Pub/Sub topics and subscriptions
2. A reconciler service (using the `regional-go-service` module) that:
   - Receives events from the dispatcher
   - Processes them according to your business logic
   - Can be configured with custom containers and environment variables

## Workqueue Service Protocol

Your reconciler should implement the workqueue proto service:

```go
type Reconciler struct {
    workqueue.UnimplementedWorkqueueServiceServer
    // your fields
}

func (r *Reconciler) Process(ctx context.Context, req *workqueue.ProcessRequest) (*workqueue.ProcessResponse, error) {
    // Process the event
    err := r.reconcile(ctx, req.Key)
    if err != nil {
        // Requeue with delay
        if delay, ok := workqueue.GetRequeueDelay(err); ok {
            return &workqueue.ProcessResponse{
                RequeueAfterSeconds: int64(delay.Seconds()),
            }, nil
        }
        // Non-retriable error
        if workqueue.IsNonRetriableError(err) {
            return nil, status.Error(codes.InvalidArgument, err.Error())
        }
        // Retriable error
        return nil, err
    }
    return &workqueue.ProcessResponse{}, nil
}
```

## Queue API

The workqueue receiver also serves `QueueService` from
`chainguard.dev/driftlessaf/workqueue`, under the `queue_name` output, which
is the module's `name` with `-wq` appended. `receiver-uris` maps each region
to the receiver. See the workqueue module's README for what it serves and
who may call it. When sharded, the hyperqueue router doesn't serve
`QueueService`, and `queue_name` is null.

## Monitoring

A dedicated dashboard module is available for monitoring:

```hcl
module "my-reconciler-dashboard" {
  source  = "driftlessaf/reconcilers/infra//modules/dashboard/workqueue"
  version = "~> 1.0"

  name = "my-reconciler"

  # Use the same values passed to the reconciler module's
  # `max-retry` and `concurrent-work` inputs.
  max_retry       = 20
  concurrent_work = 20
}
```

### Dead-letter alerting

`enable_dead_letter_alerting` (default `true`) provisions an ERROR alert that
fires when `workqueue_dead_lettered_keys` exceeds
`dead_letter_alert_threshold` (default `1`, `duration = "0s"`). The alert is
mode-aware: it filters on the standalone dispatcher service in `short` mode
and on the reconciler Job (`${name}-rec`) in `long` mode, where the
dispatcher runs inside the Job.

For GCS-backed dispatchers in either mode,
`scheduled_wait_warning_threshold` can emit a durable structured
`workqueue_scheduled_wait_high` event when an eligible key is finally claimed
after the configured duration. It defaults to `0s`
(disabled), so enabling it is an explicit per-reconciler operational policy.
The event carries only the observed and configured durations; it deliberately
omits the workqueue key to avoid leaking identifiers or creating unbounded log
labels.

**First-apply expectation:** enabling the alert (including the long-mode fix
that made it fire at all) is not silent — any reconciler whose dead-letter
queue is **already non-empty** opens an incident on the first apply that
provisions the alert. That is the alert working as intended: a non-empty DLQ
is stuck work that had been going unsignalled. Because the module is applied
per environment, this rolls out per-env on each consumer's next apply, not as
a single fleet-wide event. To stage it deliberately for an environment that
may be carrying dead-letter debt, set `enable_dead_letter_alerting = false`
for that environment, drain or inspect its DLQ, then remove the override —
the same variable is the permanent opt-out.

## Variables

See [variables.tf](./variables.tf) for all available configuration options.

## Prebuilt sidecars

In `mode = "short"`, use `raw_containers` to attach prebuilt images to the
reconciler service. The default `{}` adds nothing; nonempty values are rejected
in `mode = "long"`. Only the reconciler service receives these containers.
Keys must not overlap with `containers`, and images are neither built nor
signed by the module. Pin trusted images by digest.

This input forwards the `regional-go-service` schema. Leave `ports` empty for
sidecars: the renderer treats a container with ports as the ingress container.
Sidecars support `args`, `resources`, `env` (including secret references),
`regional-env`, `regional-cpu-idle`, and `volume_mounts` for volumes supplied
through the existing volume inputs. Sidecar `command`, `startup_probe`, and
`liveness_probe` fields are not rendered, and startup dependencies are not
configured. Use an image with a suitable entrypoint.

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
| <a name="module_reconciler"></a> [reconciler](#module\_reconciler) | ../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_reconciler-job"></a> [reconciler-job](#module\_reconciler-job) | ../../../../public/terraform-infra-common/modules/regional-go-cron | n/a |
| <a name="module_reconciler-publishes-traces"></a> [reconciler-publishes-traces](#module\_reconciler-publishes-traces) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_reenqueue"></a> [reenqueue](#module\_reenqueue) | ../../../../public/terraform-infra-common/modules/cron | n/a |
| <a name="module_workqueue-sharded"></a> [workqueue-sharded](#module\_workqueue-sharded) | ../workqueue/hyperqueue | n/a |

## Resources

| Name | Type |
| ---- | ---- |
| [google-beta_google_project_service_identity.pubsub](https://registry.terraform.io/providers/hashicorp/google-beta/latest/docs/resources/google_project_service_identity) | resource |
| [google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/cloud_run_v2_service_iam_member) | resource |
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
| [google_storage_bucket_iam_member.dlq-operators](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.queue-readers](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.queue-writers](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
| [google_storage_bucket_iam_member.reenqueue-bucket-access](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam_member) | resource |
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
| <a name="input_batch-size"></a> [batch-size](#input\_batch-size) | Optional cap on how much work to launch per dispatcher pass. | `number` | `null` | no |
| <a name="input_candidate-window-factor"></a> [candidate-window-factor](#input\_candidate-window-factor) | How far each dispatch pass shuffles its candidates, as a multiple of the keys that pass can launch (window = factor x launch slots). Any whole number is valid, there are no special steps. 0 disables the shuffle: every dispatcher takes the head of the queue, so dispatchers sharing a queue race for the same keys and lose most contested claims. Raising it spreads dispatchers over more keys, lowering lost claims, at the cost of how long a key can sit unpicked (up to the factor in passes when only one dispatcher is running). Measured with three dispatchers, lost-claim share of the slowest: 16 -> 11.2%, 24 -> 8.0%, 32 -> 6.5%, 48 -> 4.2%, 64 -> 3.4%. 48 is the smallest that keeps the slowest dispatcher under 5% and is the library default (dispatcher.DefaultCandidateWindowFactor); the module defaults to 0 so spreading is opt-in per environment. Go lower only if pick latency matters more than contention, higher only if loss is still high with more dispatchers. Above about 96 the window reaches the enumeration limit and larger values change nothing, so the input is capped at 128. | `number` | `0` | no |
| <a name="input_claim_poll"></a> [claim\_poll](#input\_claim\_poll) | Long mode only: how often, jittered by up to half either way, a job execution inside its claim\_window looks for keys to claim into its free slots. | `string` | `"10s"` | no |
| <a name="input_claim_window"></a> [claim\_window](#input\_claim\_window) | Long mode only: how long after it starts a job execution keeps claiming keys into its free slots (every claim\_poll, while it still has work in flight) instead of claiming once at startup. "0s" keeps the single pass at startup. Leave room for a key claimed at the end of the window to finish 2 minutes before job\_timeout; a window that reaches that deadline fails the job at startup. | `string` | `"0s"` | no |
| <a name="input_concurrent-work"></a> [concurrent-work](#input\_concurrent-work) | The amount of concurrent work to dispatch at a given time. | `number` | `20` | no |
| <a name="input_containers"></a> [containers](#input\_containers) | The containers to run in the service.  Each container will be run in each region. | <pre>map(object({<br/>    source = object({<br/>      base_image  = optional(string, "cgr.dev/chainguard/static:latest-glibc@sha256:bf639cba19ba56329e6907ac26a7afcdde57a80b6aa66d5100da6883196e6b82")<br/>      working_dir = string<br/>      importpath  = string<br/>      env         = optional(list(string), [])<br/>    })<br/>    command = optional(list(string), [])<br/>    args    = optional(list(string), [])<br/>    ports = optional(list(object({<br/>      name           = optional(string, "h2c")<br/>      container_port = number<br/>    })), [])<br/>    resources = optional(<br/>      object(<br/>        {<br/>          limits = optional(object(<br/>            {<br/>              cpu    = string<br/>              memory = string<br/>            }<br/>          ), null)<br/>          cpu_idle          = optional(bool)<br/>          startup_cpu_boost = optional(bool, true)<br/>        }<br/>      ),<br/>      {}<br/>    )<br/>    env = optional(list(object({<br/>      name  = string<br/>      value = optional(string)<br/>      value_source = optional(object({<br/>        secret_key_ref = object({<br/>          secret  = string<br/>          version = string<br/>        })<br/>      }), null)<br/>    })), [])<br/>    regional-env = optional(list(object({<br/>      name  = string<br/>      value = map(string)<br/>    })), [])<br/>    regional-cpu-idle = optional(map(bool), {})<br/>    volume_mounts = optional(list(object({<br/>      name       = string<br/>      mount_path = string<br/>    })), [])<br/>    startup_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number, 240)<br/>      period_seconds        = optional(number, 240)<br/>      failure_threshold     = optional(number, 1)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>    liveness_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number)<br/>      period_seconds        = optional(number)<br/>      failure_threshold     = optional(number)<br/>      http_get = optional(object({<br/>        path = optional(string)<br/>        http_headers = optional(list(object({<br/>          name  = string<br/>          value = string<br/>        })), [])<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>  }))</pre> | `{}` | no |
| <a name="input_dead_letter_alert_documentation"></a> [dead\_letter\_alert\_documentation](#input\_dead\_letter\_alert\_documentation) | Service-specific recovery guidance prepended to the dead-letter alert documentation. Include a runbook link and any precautions to take before reenqueueing keys. | `string` | `""` | no |
| <a name="input_dead_letter_alert_duration"></a> [dead\_letter\_alert\_duration](#input\_dead\_letter\_alert\_duration) | How long the dead-lettered keys count must stay above the threshold before the alert fires (e.g. '0s', '600s'). | `string` | `"0s"` | no |
| <a name="input_dead_letter_alert_renotify_interval"></a> [dead\_letter\_alert\_renotify\_interval](#input\_dead\_letter\_alert\_renotify\_interval) | How often the dead-letter alert notifies its channels again while it stays open, in seconds from '1800s' to '86400s'. Null sends no reminders. | `string` | `null` | no |
| <a name="input_dead_letter_alert_threshold"></a> [dead\_letter\_alert\_threshold](#input\_dead\_letter\_alert\_threshold) | Number of dead-lettered keys above which the alert fires. Set it to 0 to alert on a single key. | `number` | `1` | no |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Whether to enable delete protection for the service. | `bool` | `true` | no |
| <a name="input_dispatch_period"></a> [dispatch\_period](#input\_dispatch\_period) | Short mode only. Minimum spacing between dispatch passes each dispatcher instance admits, as a Go duration. Passes may overlap, and a pass with free slots lists the whole queued prefix, so a longer period bounds how many full listings a deep queue starts. Triggers inside the period are acknowledged and dropped. | `string` | `"1s"` | no |
| <a name="input_dispatcher_max_instances"></a> [dispatcher\_max\_instances](#input\_dispatcher\_max\_instances) | Optional cap on dispatcher service instances in each region, applied to each revision and to the service across revisions. Short mode only. Each instance admits its own dispatch passes, and every admitted pass with free slots lists the whole queued prefix, so a deep queue costs one full listing per admitted pass on every instance. Cloud Run may briefly exceed the cap. Unset leaves the regional-go-service defaults on a dispatcher that was never capped; to remove a cap, set 100, because unsetting it keeps the deployed service-level cap. | `number` | `null` | no |
| <a name="input_dlq_operators"></a> [dlq\_operators](#input\_dlq\_operators) | IAM members granted roles/storage.objectAdmin on the workqueue bucket for dead-letter queue operations (inspect, drain, purge). Format: "user:email" or "serviceAccount:email". | `list(string)` | `[]` | no |
| <a name="input_egress"></a> [egress](#input\_egress) | Which type of egress traffic to send through the VPC.<br/><br/>- ALL\_TRAFFIC sends all traffic through regional VPC network. This should be used if service is not expected to egress to the Internet.<br/>- PRIVATE\_RANGES\_ONLY sends only traffic to private IP addresses through regional VPC network | `string` | `"ALL_TRAFFIC"` | no |
| <a name="input_enable_dead_letter_alerting"></a> [enable\_dead\_letter\_alerting](#input\_enable\_dead\_letter\_alerting) | Whether to enable alerting for dead-lettered keys. | `bool` | `true` | no |
| <a name="input_enable_observability_iam"></a> [enable\_observability\_iam](#input\_enable\_observability\_iam) | Whether the components that run as the shared service account grant it the observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent) on the project: the short-mode reconciler and dispatcher services and the long-mode reconciler job. Set false when the caller manages these grants itself for the shared service account, to avoid overlapping non-authoritative IAM members that revoke each other on destroy. The receiver and re-enqueue components use dedicated service accounts and are unaffected. | `bool` | `true` | no |
| <a name="input_enable_profiler"></a> [enable\_profiler](#input\_enable\_profiler) | Enable continuous profiling for the service.  This has a small performance impact, which shouldn't matter for production services. | `bool` | `false` | no |
| <a name="input_error_event_ingress"></a> [error\_event\_ingress](#input\_error\_event\_ingress) | Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_execution_environment"></a> [execution\_environment](#input\_execution\_environment) | The execution environment for the service (options: EXECUTION\_ENVIRONMENT\_GEN1, EXECUTION\_ENVIRONMENT\_GEN2). | `string` | `"EXECUTION_ENVIRONMENT_GEN2"` | no |
| <a name="input_job_timeout"></a> [job\_timeout](#input\_job\_timeout) | Maximum time allowed for a single long-mode job execution (e.g. "3600s"). Every reconcile in the execution must also return 2 minutes before it, so one that would run out the clock counts as a failed attempt and dead-letters after max\_retry instead of retrying forever. Only used when mode is "long". | `string` | `"3600s"` | no |
| <a name="input_labels"></a> [labels](#input\_labels) | Additional labels to add to all resources. | `map(string)` | `{}` | no |
| <a name="input_launch_stage"></a> [launch\_stage](#input\_launch\_stage) | The launch stage of the Cloud Run service and, in long mode, of the Cloud Run job (e.g. BETA to leverage features like disk volumes). | `string` | `"GA"` | no |
| <a name="input_manage_traffic"></a> [manage\_traffic](#input\_manage\_traffic) | Whether Terraform owns the reconciler service's traffic split (short mode): 100% to the latest ready revision, which reverts an out-of-band traffic pin on the next apply. With false, a pin survives deploys and new revisions never serve. | `bool` | `false` | no |
| <a name="input_max-retry"></a> [max-retry](#input\_max-retry) | The maximum number of times a task will be retried before being moved to the dead-letter queue. Set to 0 for unlimited retries. Defaults to null so the inner workqueue module's default applies. | `number` | `null` | no |
| <a name="input_mode"></a> [mode](#input\_mode) | Reconciler mode. "short" (default) runs a long-lived Cloud Run service for the dispatcher. "long" runs a Cloud Run Job per cron tick, suitable for reconciliations that exceed Cloud Run's request timeout. | `string` | `"short"` | no |
| <a name="input_multi_regional_location"></a> [multi\_regional\_location](#input\_multi\_regional\_location) | The multi-regional location for the global workqueue bucket. Options: US, EU, ASIA. | `string` | `"US"` | no |
| <a name="input_name"></a> [name](#input\_name) | n/a | `string` | n/a | yes |
| <a name="input_network_tags"></a> [network\_tags](#input\_network\_tags) | Optional network tags on the direct VPC egress of everything that runs as<br/>service\_account: the reconciler service and the dispatcher service in short<br/>mode, and the reconciler job in long mode. Egress VPC firewall rules can target<br/>the reconciler by these tags. The receiver runs as its own account and stays<br/>untagged. Regions in regional-connector do not carry them. Null leaves every<br/>service untagged.<br/><br/>Refused at plan when shards > 1: the sharded workqueue's dispatchers do not<br/>take tags, and a partly tagged reconciler would leave them outside a firewall<br/>rule on the tags while the rule looked applied. Refusing fails closed. | `list(string)` | `null` | no |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | The channels to send notifications to. List of channel IDs | `list(string)` | `[]` | no |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_otel_resources"></a> [otel\_resources](#input\_otel\_resources) | The resource clause for the otel sidecar container. Short mode applies it to the reconciler service; long mode applies its limits to the reconciler job. Null takes the default of the module that runs the sidecar. | <pre>object({<br/>    limits = optional(object(<br/>      {<br/>        cpu    = string<br/>        memory = string<br/>      }<br/>    ), null)<br/>    cpu_idle          = optional(bool)<br/>    startup_cpu_boost = optional(bool)<br/>  })</pre> | `null` | no |
| <a name="input_paused"></a> [paused](#input\_paused) | Controls automatic dispatch and dead-letter reenqueue for an unsharded workqueue. Null preserves existing scheduling behavior; true pauses and false explicitly resumes. Already-running reconciles can finish; manual invocations remain available. | `bool` | `null` | no |
| <a name="input_primary-region"></a> [primary-region](#input\_primary-region) | The primary region for single-homed resources like the reenqueue job. Defaults to the first region in the regions map. | `string` | `null` | no |
| <a name="input_product"></a> [product](#input\_product) | The product that this service belongs to. | `string` | `""` | no |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | n/a | `string` | n/a | yes |
| <a name="input_project_number"></a> [project\_number](#input\_project\_number) | Optional project number of project\_id, used to build tag binding parents. When<br/>set, the module does not read the google\_project data source. Pass it when a<br/>caller uses a module-level depends\_on, which would otherwise defer the data<br/>source to apply and force every tag binding to be replaced. Must be known at<br/>plan time (for example the number of an existing project read from a<br/>`google_project` data source with no `depends_on`); leave it unset when the<br/>project is created in the same apply. | `string` | `null` | no |
| <a name="input_queue_readers"></a> [queue\_readers](#input\_queue\_readers) | IAM members granted read-only access (roles/storage.objectViewer) to the<br/>workqueue bucket. For producers that read the queue's depth to decide whether<br/>to enqueue more — see gcs.QueuedDepth. The two other bindings onto this bucket<br/>both grant delete, which is more than a count needs. | `list(string)` | `[]` | no |
| <a name="input_raw_containers"></a> [raw\_containers](#input\_raw\_containers) | Additional prebuilt containers for the reconciler service in short mode only; keys must not collide with containers. Uses regional-go-service's raw\_containers schema. Images are neither built nor signed by this module; pin trusted images by digest. Sidecars must leave ports empty. The service renderer supports args, resources, env, regional-env, regional-cpu-idle and volume\_mounts for sidecars, but does not apply command, startup\_probe or liveness\_probe, or configure startup dependencies. | <pre>map(object({<br/>    image   = string<br/>    command = optional(list(string), [])<br/>    args    = optional(list(string), [])<br/>    ports = optional(list(object({<br/>      name           = optional(string, "http1")<br/>      container_port = number<br/>    })), [])<br/>    resources = optional(<br/>      object(<br/>        {<br/>          limits = optional(object(<br/>            {<br/>              cpu    = string<br/>              memory = string<br/>            }<br/>          ), null)<br/>          cpu_idle          = optional(bool)<br/>          startup_cpu_boost = optional(bool, true)<br/>        }<br/>      ),<br/>      {}<br/>    )<br/>    env = optional(list(object({<br/>      name  = string<br/>      value = optional(string)<br/>      value_source = optional(object({<br/>        secret_key_ref = object({<br/>          secret  = string<br/>          version = string<br/>        })<br/>      }), null)<br/>    })), [])<br/>    regional-env = optional(list(object({<br/>      name  = string<br/>      value = map(string)<br/>    })), [])<br/>    regional-cpu-idle = optional(map(bool), {})<br/>    volume_mounts = optional(list(object({<br/>      name       = string<br/>      mount_path = string<br/>    })), [])<br/>    startup_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      // GCP Terraform provider defaults differ from Cloud Run defaults.<br/>      // See https://cloud.google.com/run/docs/configuring/healthchecks#tcp-startup-probe<br/>      period_seconds    = optional(number, 240)<br/>      timeout_seconds   = optional(number, 240)<br/>      failure_threshold = optional(number, 1)<br/>      http_get = optional(object({<br/>        path = string<br/>        port = optional(number)<br/>      }), null)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        service = optional(string)<br/>        port    = optional(number)<br/>      }), null)<br/>    }))<br/>    liveness_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      // GCP Terraform provider defaults differ from Cloud Run defaults.<br/>      // See https://cloud.google.com/run/docs/configuring/healthchecks#tcp-startup-probe<br/>      period_seconds    = optional(number, 240)<br/>      timeout_seconds   = optional(number, 240)<br/>      failure_threshold = optional(number, 1)<br/>      http_get = optional(object({<br/>        path = string<br/>        port = optional(number)<br/>      }), null)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        service = optional(string)<br/>        port    = optional(number)<br/>      }), null)<br/>    }))<br/>  }))</pre> | `{}` | no |
| <a name="input_receiver_ingress"></a> [receiver\_ingress](#input\_receiver\_ingress) | Ingress traffic setting for the workqueue receiver Cloud Run service. Defaults to INGRESS\_TRAFFIC\_INTERNAL\_ONLY. Set INGRESS\_TRAFFIC\_ALL to allow IAM-gated callers outside this project's VPC (e.g. a cross-project Cloud Run / GKE caller without VPC peering) to enqueue; the receiver still requires roles/run.invoker. | `string` | `"INGRESS_TRAFFIC_INTERNAL_ONLY"` | no |
| <a name="input_reconciler_invokers"></a> [reconciler\_invokers](#input\_reconciler\_invokers) | IAM members granted roles/run.invoker on the reconciler Cloud Run Job in long mode, allowing them to execute it by hand to drain the workqueue without waiting for its schedule. Ignored in short mode. Format: "user:email", "group:email", or "serviceAccount:email". | `list(string)` | `[]` | no |
| <a name="input_reenqueue_invokers"></a> [reenqueue\_invokers](#input\_reenqueue\_invokers) | IAM members granted roles/run.invoker on the (manually-triggered) reenqueue Cloud Run job, allowing them to execute it to requeue dead-lettered workqueue items. Format: "user:email", "group:email", or "serviceAccount:email". | `list(string)` | `[]` | no |
| <a name="input_reenqueue_schedule"></a> [reenqueue\_schedule](#input\_reenqueue\_schedule) | Cron schedule on which the reenqueue job periodically drains the dead-letter queue, so transient dead-letters (e.g. an upstream 5xx that outlasts the retry budget) self-heal without an operator. When null (the default) the job stays paused for manual invocation only. Genuinely-permanent failures dead-letter again on the next run and keep the DLQ alert firing. | `string` | `null` | no |
| <a name="input_regional-concurrent-work"></a> [regional-concurrent-work](#input\_regional-concurrent-work) | Optional cap on concurrent work in each dispatcher region. Defaults to ceil(concurrent-work / number of regions) when unset. Must be a positive integer when set. The global concurrent-work cap also applies. | `number` | `null` | no |
| <a name="input_regional-connector"></a> [regional-connector](#input\_regional-connector) | Forwarded to regional-go-service (reconciler, dispatcher, receiver) and<br/>regional-go-cron (long-mode reconciler-job). Optional per-region Serverless<br/>VPC Access connector, keyed by region name, as a fully qualified id<br/>projects/<project>/locations/<region>/connectors/<name>. A region present here<br/>egresses through the connector instead of direct VPC egress — either because<br/>Cloud NAT does not translate direct VPC egress from a Shared-VPC service<br/>project, or to amortize network-interface provisioning across instances<br/>instead of allocating one per instance/revision.<br/><br/>Not forwarded when shards > 1 — the sharded workqueue path (workqueue/hyperqueue)<br/>does not currently support a connector. | `map(string)` | `{}` | no |
| <a name="input_regional-volumes"></a> [regional-volumes](#input\_regional-volumes) | The volumes to make available to the containers in the service for mounting. | <pre>list(object({<br/>    name = string<br/>    gcs = optional(map(object({<br/>      bucket        = string<br/>      read_only     = optional(bool, true)<br/>      mount_options = optional(list(string), [])<br/>    })), {})<br/>    nfs = optional(map(object({<br/>      server    = string<br/>      path      = string<br/>      read_only = optional(bool, true)<br/>    })), {})<br/>  }))</pre> | `[]` | no |
| <a name="input_regions"></a> [regions](#input\_regions) | A map from region names to a network and subnetwork.  A service will be created in each region configured to egress the specified traffic via the specified subnetwork. | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_request_timeout_seconds"></a> [request\_timeout\_seconds](#input\_request\_timeout\_seconds) | The request timeout for the service in seconds. | `number` | `300` | no |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_scaling"></a> [scaling](#input\_scaling) | The scaling configuration for the service. max\_instances bounds each revision individually; service\_max\_instances additionally bounds all revisions receiving traffic combined, which Cloud Run requires when per-instance ephemeral disk reservations must fit the regional quota across rollouts. | <pre>object({<br/>    min_instances                    = optional(number, 0)<br/>    max_instances                    = optional(number, 100)<br/>    service_max_instances            = optional(number)<br/>    max_instance_request_concurrency = optional(number, 1000)<br/>  })</pre> | `{}` | no |
| <a name="input_schedule"></a> [schedule](#input\_schedule) | Long mode only: the unix-cron schedule on which Cloud Scheduler starts a job execution in each region, either "* * * * *" or "*/N * * * *" with N from 1 to 15. Every execution bills at least one minute of the full job shape (Cloud Run Jobs' minimum), even when the queue is empty, so a queue that is usually idle can trade pickup latency for cost with e.g. "*/5 * * * *". A key enqueued while no execution is running waits for the next tick. | `string` | `"* * * * *"` | no |
| <a name="input_scheduled_wait_warning_threshold"></a> [scheduled\_wait\_warning\_threshold](#input\_scheduled\_wait\_warning\_threshold) | Duration after which claiming an eligible GCS workqueue key emits a structured warning (for example, "1h"). Set to "0s" to disable. | `string` | `"0s"` | no |
| <a name="input_service_account"></a> [service\_account](#input\_service\_account) | The service account as which to run the reconciler service. | `string` | n/a | yes |
| <a name="input_shards"></a> [shards](#input\_shards) | Number of workqueue shards. When 1, uses the standard workqueue. When >1, uses hyperqueue. | `number` | `1` | no |
| <a name="input_slo"></a> [slo](#input\_slo) | Configuration for setting up SLO for the cloud run service | <pre>object({<br/>    enable          = optional(bool, false)<br/>    enable_alerting = optional(bool, false)<br/>    success = optional(object(<br/>      {<br/>        multi_region_goal = optional(number, 0.999)<br/>        per_region_goal   = optional(number, 0.999)<br/>      }<br/>    ), null)<br/>    monitor_gclb = optional(bool, false)<br/>  })</pre> | `{}` | no |
| <a name="input_team"></a> [team](#input\_team) | Team label to apply to resources (replaces deprecated 'squad'). | `string` | n/a | yes |
| <a name="input_trace_event_ingress"></a> [trace\_event\_ingress](#input\_trace\_event\_ingress) | Optional CloudEvents broker for agent-trace emission. When set, the reconciler service account is authorized to publish to the named broker and EVENT\_INGRESS\_URI is appended to every reconciler container's regional env; agenttrace then emits dev.chainguard.driftlessaf.agent.trace.v1 events per agent invocation. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_volumes"></a> [volumes](#input\_volumes) | The volumes to attach to the reconciler in both modes: the short-mode service receives every entry, and the long-mode job receives the empty\_dir entries only (csi and secret volumes are service-only). | <pre>list(object({<br/>    name = string<br/>    empty_dir = optional(object({<br/>      medium     = optional(string, "MEMORY")<br/>      size_limit = optional(string, "1Gi")<br/>    }), null)<br/>    secret = optional(object({<br/>      secret = string<br/>      items = list(object({<br/>        version = string<br/>        path    = string<br/>      }))<br/>    }), null)<br/>    csi = optional(object({<br/>      driver = string<br/>      volume_attributes = optional(object({<br/>        bucketName = string<br/>      }), null)<br/>    }), null)<br/>  }))</pre> | `[]` | no |
| <a name="input_workqueue_cpu_idle"></a> [workqueue\_cpu\_idle](#input\_workqueue\_cpu\_idle) | Set to false for a region in order to use instance-based billing for workqueue services (dispatcher and receiver). Defaults to true. To control reconciler cpu\_idle, use the 'regional-cpu-idle' field in the 'containers' variable. | `map(map(bool))` | <pre>{<br/>  "dispatcher": {},<br/>  "receiver": {}<br/>}</pre> | no |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_access_policy"></a> [access\_policy](#output\_access\_policy) | Receiver access policy and dispatcher and reenqueue invocation grants for the inline workqueue. Null when sharded. Excludes inherited and out-of-band IAM grants. |
| <a name="output_bucket"></a> [bucket](#output\_bucket) | The name of the GCS bucket backing the workqueue (null when sharded; each shard manages its own bucket). |
| <a name="output_dispatch_batch_size"></a> [dispatch\_batch\_size](#output\_dispatch\_batch\_size) | Resolved per-pass batch size and, in long mode, per-execution concurrency limit. |
| <a name="output_dispatch_paused"></a> [dispatch\_paused](#output\_dispatch\_paused) | Configured pause state for automatic workqueue dispatch. Already-running reconciles and manual invocations can finish. |
| <a name="output_queue_name"></a> [queue\_name](#output\_queue\_name) | The name the workqueue receiver serves QueueService under, the module's name with -wq appended. Null when sharded, since the hyperqueue router doesn't serve QueueService. |
| <a name="output_receiver"></a> [receiver](#output\_receiver) | The workqueue receiver object for connecting triggers. When sharded, this is the hyperqueue router. |
| <a name="output_receiver-uris"></a> [receiver-uris](#output\_receiver-uris) | The URIs of the workqueue receiver service by region. When sharded, these are the hyperqueue router's URIs. |
| <a name="output_reconciler-service"></a> [reconciler-service](#output\_reconciler-service) | The reconciler that workqueue dispatchers deliver to, shaped for the workqueue module's reconciler-service input. In short mode the value depends on the reconciler Cloud Run service; in long mode the reconciler is a Job and the name is a literal. |
| <a name="output_reconciler-uris"></a> [reconciler-uris](#output\_reconciler-uris) | The URIs of the reconciler service by region (short mode only). |
| <a name="output_reconciler_invocation_grants"></a> [reconciler\_invocation\_grants](#output\_reconciler\_invocation\_grants) | In long mode, the run.invoker binding on the reconciler Cloud Run Job, keyed by region: its invoker service account plus reconciler\_invokers. Empty in short mode. |
| <a name="output_reconciler_scaling"></a> [reconciler\_scaling](#output\_reconciler\_scaling) | Rendered revision and service instance limits by region in short mode; empty in long mode. |
| <a name="output_reenqueue_job"></a> [reenqueue\_job](#output\_reenqueue\_job) | The name and region of the Cloud Run job that requeues dead-lettered keys. Null when sharded. |
| <a name="output_runtime_tag_bindings"></a> [runtime\_tag\_bindings](#output\_runtime\_tag\_bindings) | Cloud Run tag bindings for the reconciler and inline workqueue runtimes, keyed by role then region/tag key. |
| <a name="output_vpc_egress"></a> [vpc\_egress](#output\_vpc\_egress) | Per region, the VPC egress setting and network tags of each Cloud Run resource this module runs, read from the planned resources: the reconciler (the service in short mode, the job in long mode), the workqueue dispatcher service (null unless short mode with one shard) and the receiver (null when sharded). |
<!-- END_TF_DOCS -->
