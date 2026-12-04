<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
| ---- | ------- |
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.9 |

## Providers

No providers.

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_cloudevents-issues"></a> [cloudevents-issues](#module\_cloudevents-issues) | ../cloudevents-workqueue | n/a |
| <a name="module_cloudevents-prs"></a> [cloudevents-prs](#module\_cloudevents-prs) | ../cloudevents-workqueue | n/a |
| <a name="module_dashboard"></a> [dashboard](#module\_dashboard) | ../dashboard/reconciler | n/a |
| <a name="module_reconciler"></a> [reconciler](#module\_reconciler) | ../regional-go-reconciler | n/a |

## Resources

No resources.

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_batch-size"></a> [batch-size](#input\_batch-size) | Optional limit on work launched by each dispatcher pass. In long mode this caps concurrent reconciles in one Job execution without lowering concurrent-work across executions. Null keeps the regional default. | `number` | `null` | no |
| <a name="input_broker"></a> [broker](#input\_broker) | A map from region names to the Pub/Sub topic used as a CloudEvents broker | `map(string)` | n/a | yes |
| <a name="input_claim_window"></a> [claim\_window](#input\_claim\_window) | Long mode only: how long after it starts a job execution keeps claiming keys into its free slots (every claim\_poll, while it still has work in flight) instead of claiming once at startup. "0s" keeps the single pass at startup. Leave room within job\_timeout for a key claimed at the end of the window to finish. | `string` | `"0s"` | no |
| <a name="input_concurrent-work"></a> [concurrent-work](#input\_concurrent-work) | The amount of concurrent work to dispatch at a given time. | `number` | `1` | no |
| <a name="input_containers"></a> [containers](#input\_containers) | The containers to run in the service. | <pre>map(object({<br/>    source = object({<br/>      base_image  = optional(string, "cgr.dev/chainguard/git:latest@sha256:3f0d26b94f771fa99a083105ebad14e2386e7860e68d13e5e70ae1fb42629e25")<br/>      working_dir = string<br/>      importpath  = string<br/>      env         = optional(list(string), [])<br/>    })<br/>    args = optional(list(string), [])<br/>    ports = optional(list(object({<br/>      name           = optional(string, "h2c")<br/>      container_port = number<br/>    })), [])<br/>    resources = optional(<br/>      object(<br/>        {<br/>          limits = optional(object(<br/>            {<br/>              cpu    = string<br/>              memory = string<br/>            }<br/>          ), null)<br/>          cpu_idle          = optional(bool)<br/>          startup_cpu_boost = optional(bool, true)<br/>        }<br/>      ),<br/>      {}<br/>    )<br/>    env = optional(list(object({<br/>      name  = string<br/>      value = optional(string)<br/>      value_source = optional(object({<br/>        secret_key_ref = object({<br/>          secret  = string<br/>          version = string<br/>        })<br/>      }), null)<br/>    })), [])<br/>    regional-env = optional(list(object({<br/>      name  = string<br/>      value = map(string)<br/>    })), [])<br/>    regional-cpu-idle = optional(map(bool), {})<br/>    volume_mounts = optional(list(object({<br/>      name       = string<br/>      mount_path = string<br/>    })), [])<br/>    startup_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number, 240)<br/>      period_seconds        = optional(number, 240)<br/>      failure_threshold     = optional(number, 1)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>    liveness_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number)<br/>      period_seconds        = optional(number)<br/>      failure_threshold     = optional(number)<br/>      http_get = optional(object({<br/>        path = optional(string)<br/>        http_headers = optional(list(object({<br/>          name  = string<br/>          value = string<br/>        })), [])<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>  }))</pre> | n/a | yes |
| <a name="input_dashboard_alerts"></a> [dashboard\_alerts](#input\_dashboard\_alerts) | Alert configurations for the dashboard | `any` | `{}` | no |
| <a name="input_dashboard_labels"></a> [dashboard\_labels](#input\_dashboard\_labels) | Additional labels for the dashboard | `map(string)` | `{}` | no |
| <a name="input_dashboard_service_sections"></a> [dashboard\_service\_sections](#input\_dashboard\_service\_sections) | Service-specific dashboard sections (outputs of dashboard/sections/* modules) appended to this reconciler's dashboard. A reconciler whose own metrics answer a question the generic sections cannot renders them here rather than in a second dashboard nobody opens. | `list(any)` | `[]` | no |
| <a name="input_dead_letter_alert_duration"></a> [dead\_letter\_alert\_duration](#input\_dead\_letter\_alert\_duration) | How long the dead-lettered keys count must stay above the threshold before the alert fires (e.g. '0s', '600s'). | `string` | `"0s"` | no |
| <a name="input_dead_letter_alert_threshold"></a> [dead\_letter\_alert\_threshold](#input\_dead\_letter\_alert\_threshold) | Number of dead-lettered keys above which the alert fires. | `number` | `1` | no |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Protect the reconciler and workqueue from deletion. Intake subscriber services are unprotected so paused can remove them; drain or export their Pub/Sub backlogs and dead letters before pausing. | `bool` | `true` | no |
| <a name="input_dispatch_control"></a> [dispatch\_control](#input\_dispatch\_control) | Optional schema-1 GCS runtime control for dispatcher passes and dead-letter reenqueue. The module grants dedicated dispatcher and reenqueue identities objectViewer on the control bucket; the caller grants its existing shared dispatcher identity the same read-only access. Null leaves existing behavior unchanged. Shadow observes without holding; enforce refuses off, missing or unreadable records. | <pre>object({<br/>    bucket = string<br/>    name   = string<br/>    mode   = optional(string, "enforce")<br/>  })</pre> | `null` | no |
| <a name="input_dispatch_paused"></a> [dispatch\_paused](#input\_dispatch\_paused) | Pauses automatic dispatch and dead-letter reenqueue while retaining intake. Null follows paused for compatibility. A full pause always stops dispatch. Already-running reconciles and manual invocations can continue. | `bool` | `null` | no |
| <a name="input_dlq_operators"></a> [dlq\_operators](#input\_dlq\_operators) | IAM members granted roles/storage.objectAdmin on the workqueue bucket for dead-letter queue operations (inspect, drain, purge). Format: "user:email" or "serviceAccount:email". | `list(string)` | `[]` | no |
| <a name="input_drop_shared_types"></a> [drop\_shared\_types](#input\_drop\_shared\_types) | ce-types whose shared-broker PR-event subscriptions to remove once the broker ingress routes them to their extra\_brokers topics. Only subscriptions filtered on exactly that type are removed. Forwarded to cloudevents-workqueue. | `set(string)` | `[]` | no |
| <a name="input_egress"></a> [egress](#input\_egress) | Which type of egress traffic to send through the VPC. | `string` | `"PRIVATE_RANGES_ONLY"` | no |
| <a name="input_error_event_ingress"></a> [error\_event\_ingress](#input\_error\_event\_ingress) | Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_extra_brokers"></a> [extra\_brokers](#input\_extra\_brokers) | Additional broker topics keyed by ce-type then region, such as entries from the cloudevent-broker `dedicated` output. The PR-event subscription gets a parallel subscription on that topic for each listed type it consumes, alongside the shared-broker one. Forwarded to cloudevents-workqueue. | `map(map(string))` | `{}` | no |
| <a name="input_fan_in_region"></a> [fan\_in\_region](#input\_fan\_in\_region) | Optional serving region for events from broker regions without a local subscriber. Null subscribes only in serving regions. Cross-project topics require the deployer to have pubsub.topics.attachSubscription. | `string` | `null` | no |
| <a name="input_filters"></a> [filters](#input\_filters) | CloudEvents filters for selecting events to process (applied to both issue and PR events) | `list(map(string))` | `[]` | no |
| <a name="input_issue_priority"></a> [issue\_priority](#input\_issue\_priority) | Priority for issue events in the workqueue | `number` | `50` | no |
| <a name="input_launch_stage"></a> [launch\_stage](#input\_launch\_stage) | The launch stage of the Cloud Run service (e.g. BETA to leverage features like disk volumes). | `string` | `"GA"` | no |
| <a name="input_max-retry"></a> [max-retry](#input\_max-retry) | The maximum number of times a task will be retried. | `number` | `3` | no |
| <a name="input_microvm"></a> [microvm](#input\_microvm) | Add the microvm dashboard sections (control-plane + agent-pod metrics). The agent-pod section is scoped to the reconciler's octo-sts identity, which by convention equals the GKE namespace its microvm agents run in. Requires octo\_sts\_identity to be set. | `bool` | `false` | no |
| <a name="input_mode"></a> [mode](#input\_mode) | Reconciler mode: short runs Cloud Run services; long runs a Cloud Run Job per dispatch tick. | `string` | `"short"` | no |
| <a name="input_name"></a> [name](#input\_name) | Name for the reconciler service | `string` | n/a | yes |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | Notification channels for alerts | `list(string)` | `[]` | no |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_octo_sts_identity"></a> [octo\_sts\_identity](#input\_octo\_sts\_identity) | The reconciler's octo-sts identity (the same value passed to the binary as<br/>OCTO\_IDENTITY). Used only to scope PR events when own\_prs\_only is set, since<br/>changemanager names this reconciler's branches "<octo\_sts\_identity>/...".<br/>Filter-only here: unlike github-metapathreconciler this module wires no auth to<br/>it (the binary handles GitHub auth itself). | `string` | `""` | no |
| <a name="input_own_prs_only"></a> [own\_prs\_only](#input\_own\_prs\_only) | Scope the PR-event subscription to PRs this reconciler authored — those on<br/>branches named "<octo\_sts\_identity>/...". Never affects the issues subscription<br/>(issue events carry no headbranch).<br/><br/>Defaults true, since most reconcilers only act on their own PRs. Set false for<br/>reconcilers that act on PRs they did NOT author, since scoping to own branches<br/>would hide those PRs. | `bool` | `true` | no |
| <a name="input_paused"></a> [paused](#input\_paused) | Removes issue/PR intake services, subscriptions and their Pub/Sub backlogs and dead letters, and stops automatic dispatch. Drain or export intake before pausing. Unpausing does not replay discarded or missed events; use a fresh event or explicit enqueue. Workqueue keys remain, and already-running reconciles can finish. Set false explicitly to resume dispatch unless dispatch\_paused is true. When dispatch\_paused is null, removing paused restores null and can leave the scheduler paused. Null retains intake; dispatch\_paused controls scheduling when set. | `bool` | `null` | no |
| <a name="input_pr_priority"></a> [pr\_priority](#input\_pr\_priority) | Priority for PR events in the workqueue | `number` | `200` | no |
| <a name="input_primary-region"></a> [primary-region](#input\_primary-region) | Primary region for the service | `string` | n/a | yes |
| <a name="input_product"></a> [product](#input\_product) | Product label for the service | `string` | n/a | yes |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | The GCP project ID | `string` | n/a | yes |
| <a name="input_regions"></a> [regions](#input\_regions) | A map from region names to a network and subnetwork. | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_request_timeout_seconds"></a> [request\_timeout\_seconds](#input\_request\_timeout\_seconds) | The request timeout for the service in seconds. | `number` | `300` | no |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_scaling"></a> [scaling](#input\_scaling) | Scaling configuration for the reconciler service, forwarded to regional-go-reconciler. max\_instance\_request\_concurrency bounds how many reconciles share one instance; set it to 1 for per-key work (clones, builds, agents) too heavy to share. Applies in short mode only: a long-mode reconciler is a Cloud Run Job and has no service to scale. | <pre>object({<br/>    min_instances                    = optional(number, 0)<br/>    max_instances                    = optional(number, 100)<br/>    service_max_instances            = optional(number)<br/>    max_instance_request_concurrency = optional(number, 1000)<br/>  })</pre> | `{}` | no |
| <a name="input_service_account"></a> [service\_account](#input\_service\_account) | Service account email to run the reconciler | `string` | n/a | yes |
| <a name="input_team"></a> [team](#input\_team) | Team label for the service | `string` | n/a | yes |
| <a name="input_trace_event_ingress"></a> [trace\_event\_ingress](#input\_trace\_event\_ingress) | Optional CloudEvents broker for agent-trace emission, forwarded to the underlying reconciler. When set, the reconciler is authorized to publish to the named broker and EVENT\_INGRESS\_URI is populated on the reconciler containers. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_dispatch_batch_size"></a> [dispatch\_batch\_size](#output\_dispatch\_batch\_size) | Resolved per-pass batch size and, in long mode, per-execution concurrency limit. |
| <a name="output_dispatch_control"></a> [dispatch\_control](#output\_dispatch\_control) | Dispatch control forwarded to the regional reconciler; null leaves dispatch ungated. |
| <a name="output_dispatch_paused"></a> [dispatch\_paused](#output\_dispatch\_paused) | Configured automatic-dispatch pause; null preserves existing scheduler management. |
| <a name="output_intake_targets"></a> [intake\_targets](#output\_intake\_targets) | Issue and PR event targets by source region; empty while paused. |
| <a name="output_receiver"></a> [receiver](#output\_receiver) | The workqueue receiver object for connecting triggers. |
<!-- END_TF_DOCS -->
