# `hyperqueue`

This module provisions a "sharded" workqueue.  Behind the scenes, this
provisions N workqueues and stands up a unified workqueue API endpoint that
distributes work consistently over those N shards.  Consistently meaning the
same key will always route to the same shard, which is important for preserving
our concurrency semantics and retaining the ability to fetch key status.

## When should I use the hyperqueue?

The hyperqueue was designed to handle a particular scenario where the workqueue
is dealing with an extraordinarily high volume of keys that each process in a
relatively short amount of time (a torrent, not a trickle).

For example, when we load tested processing Wolfi APKs (300k keys) the latency
to Enumerate our key space and feed work into the system spiked to O(60s), but
each key was only taking O(5-10s) to process.  This meant that we effectively
could not keep the workqueue's concurrency target saturated.  However, when
spread over 5 shards, the Enumerate latency dropped to the point where we could
keep up.

The two metrics to pay attention to from the standard workqueue dashboard are:
1. `Enumerate latency (p95)`, and
2. `Time to completion (p95 by priority)`

The best way to pick a sharding factor is a load test, and the goal should be
for the former to be as low as possible, but ideally close to or lower than the
latter.  If there is a high `Amount of work queued` but we are not keeping the
`Amount of work in progress` at the concurrency target, then the shard factors
_likely_ need adjustment (check the latencies above!).

`scheduled_wait_warning_threshold` is forwarded to every shard dispatcher. It
defaults to `0s` (disabled), so each hyperqueue opts into durable high-wait
warnings explicitly.

# Warning: changing the sharding factor

A notable danger of this approach is that changing the sharding factor will mean
that keys will be reassigned and until the key space is flushed and requeued
that keys may exist on two different shards (pre- and post-) and violate the
concurrency properties of the workqueue.  The safest rollout option for
resharding is:
1. **Pause** - stop queuing new work, sharding will change mappings
2. **Drain / Flush** - either wait for work to complete or forcibly delete
3. **Reshard** - we can roll this out during the drain, so long as nothing is calling enqueue
4. **Unpause** - once the queues are empty
5. **Resync** - if we forcibly drained, then forcing a resync ensures that all keys are reconciled to a good state


<!-- BEGIN_TF_DOCS -->
## Requirements

No requirements.

## Providers

| Name | Version |
| ---- | ------- |
| <a name="provider_google"></a> [google](#provider\_google) | n/a |

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_hyperqueue-calls-receiver"></a> [hyperqueue-calls-receiver](#module\_hyperqueue-calls-receiver) | ../../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_hyperqueue-service"></a> [hyperqueue-service](#module\_hyperqueue-service) | ../../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_workqueue"></a> [workqueue](#module\_workqueue) | ../ | n/a |

## Resources

| Name | Type |
| ---- | ---- |
| [google_service_account.hyperqueue](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_backoff_floor"></a> [backoff\_floor](#input\_backoff\_floor) | Whether a key that failed keeps its backoff and its attempt count when it is enqueued again during that backoff. Off (the default), such an enqueue is new input: it cuts the wait short and starts the attempts again, so a key that is enqueued more often than its backoff lasts does not reach max-retry. On, consecutive failed reconciliations count toward max-retry through such enqueues, and new input for a key in a failure backoff waits for that backoff. It covers a failed reconciliation only: a requeue the reconciler asks for sets the attempts back to 0 and, like an attempt interrupted when the dispatcher stops, waits without this floor, so an enqueue during that wait starts the attempts again. | `bool` | `false` | no |
| <a name="input_batch-size"></a> [batch-size](#input\_batch-size) | Optional cap on how much work to launch per dispatcher pass. | `number` | `null` | no |
| <a name="input_bucket_location"></a> [bucket\_location](#input\_bucket\_location) | Optional Cloud Storage location for the workqueue bucket, either a region (for example 'us-central1') or a multi-region ('US', 'EU', 'ASIA'). When null, the bucket uses multi\_regional\_location. WARNING: changing the location of an existing queue replaces the bucket (force\_destroy is true), which discards every queued, in-progress and dead-letter object. Only set it on a new queue or after draining the queue. | `string` | `null` | no |
| <a name="input_concurrent-work"></a> [concurrent-work](#input\_concurrent-work) | The amount of concurrent work to dispatch at a given time (distributed across shards). | `number` | n/a | yes |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Whether to enable delete protection for the service. | `bool` | `true` | no |
| <a name="input_enable_dead_letter_alerting"></a> [enable\_dead\_letter\_alerting](#input\_enable\_dead\_letter\_alerting) | Whether to enable alerting for dead-lettered keys. | `bool` | `true` | no |
| <a name="input_error_event_ingress"></a> [error\_event\_ingress](#input\_error\_event\_ingress) | Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_labels"></a> [labels](#input\_labels) | Labels to apply to the workqueue resources. | `map(string)` | `{}` | no |
| <a name="input_max-retry"></a> [max-retry](#input\_max-retry) | The maximum number of retry attempts before a task is moved to the dead letter queue. | `number` | `20` | no |
| <a name="input_multi_regional_location"></a> [multi\_regional\_location](#input\_multi\_regional\_location) | The multi-regional location for the workqueue buckets. | `string` | `"US"` | no |
| <a name="input_name"></a> [name](#input\_name) | n/a | `string` | n/a | yes |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | List of notification channels to alert. | `list(string)` | n/a | yes |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_product"></a> [product](#input\_product) | Product label to apply to the service. | `string` | `"unknown"` | no |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | n/a | `string` | n/a | yes |
| <a name="input_project_number"></a> [project\_number](#input\_project\_number) | Optional project number of project\_id, used to build tag binding parents. When<br/>set, the module does not read the google\_project data source. Pass it when a<br/>caller uses a module-level depends\_on, which would otherwise defer the data<br/>source to apply and force every tag binding to be replaced. Must be known at<br/>plan time (for example the number of an existing project read from a<br/>`google_project` data source with no `depends_on`); leave it unset when the<br/>project is created in the same apply. | `string` | `null` | no |
| <a name="input_reconciler-service"></a> [reconciler-service](#input\_reconciler-service) | The name of the reconciler service that the workqueue will dispatch work to. | <pre>object({<br/>    name = string<br/>  })</pre> | n/a | yes |
| <a name="input_regional-concurrent-work"></a> [regional-concurrent-work](#input\_regional-concurrent-work) | Optional cap on concurrent work in each dispatcher region, distributed across shards. Must be a positive integer when set. The global concurrent-work cap also applies. | `number` | `null` | no |
| <a name="input_regions"></a> [regions](#input\_regions) | A map from region names to a network and subnetwork. | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags forwarded to every shard workqueue and to the hyperqueue router service, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_scheduled_wait_warning_threshold"></a> [scheduled\_wait\_warning\_threshold](#input\_scheduled\_wait\_warning\_threshold) | Duration after which a shard dispatcher claiming an eligible GCS workqueue key emits a structured warning (for example, "1h"). Set to "0s" to disable. | `string` | `"0s"` | no |
| <a name="input_shards"></a> [shards](#input\_shards) | Number of workqueue shards (2-5). Each shard is an independent workqueue. | `number` | `2` | no |
| <a name="input_team"></a> [team](#input\_team) | Team label to apply to resources. | `string` | n/a | yes |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_backoff_floor"></a> [backoff\_floor](#output\_backoff\_floor) | Whether each shard's failed keys keep their backoff and attempt count when enqueued again, keyed by shard. |
| <a name="output_receiver"></a> [receiver](#output\_receiver) | The hyperqueue router service (clients queue work here) |
| <a name="output_tag_binding_parents"></a> [tag\_binding\_parents](#output\_tag\_binding\_parents) | The parent of every shard workqueue Pub/Sub tag binding, keyed by shard. |
| <a name="output_uris"></a> [uris](#output\_uris) | The URIs of the hyperqueue router service by region. |
<!-- END_TF_DOCS -->
