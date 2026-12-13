# GitHub Path Reconciler Module

This module creates a GitHub path reconciliation system that monitors file paths in a GitHub repository and reconciles them when they change. It combines a regional-go-reconciler with both periodic (cron-based) and event-driven (push-based) reconciliation.

## Usage

```hcl
module "path-reconciler" {
  source  = "driftlessaf/reconcilers/infra//modules/github-path-reconciler"
  version = "~> 1.0"

  project_id     = var.project_id
  name           = "my-path-reconciler"
  primary-region = "us-central1"
  regions        = var.regions

  service_account = google_service_account.reconciler.email

  # Container configuration
  containers = {
    reconciler = {
      source = {
        working_dir = path.module
        importpath  = "./cmd/reconciler"
      }
      ports = [{
        container_port = 8080
      }]
      env = [{
        name  = "OCTO_IDENTITY"
        value = "my-reconciler"
      }]
    }
  }

  # Repositories to watch, each with its own path patterns and resync period
  repos = [{
    owner = "my-org"
    repo  = "my-repo"

    # Path patterns to match (with exactly one capture group each)
    path_patterns = [
      "configs/(.+\\.yaml)",  # Match YAML files in configs/
      "deployments/(.+)",     # Match everything in deployments/
    ]

    # Resync every 6 hours
    resync_period_hours = 6
  }]

  octo_sts_identity = "my-reconciler"

  # Event broker for push notifications
  broker = var.github_events_broker

  notification_channels = var.notification_channels
  team                  = "platform"
  product               = "infrastructure"
}
```

## Features

- **Path Pattern Matching**: Define regex patterns to match specific file paths
- **Dual Reconciliation Modes**:
  - **Event-Driven**: Responds immediately to push events with high priority
  - **Periodic**: Full repository scan on a configurable schedule
- **Built-in Workqueue**: Integrated workqueue with priority support
- **Regional Deployment**: Deploy reconciler services across multiple regions
- **Pausable**: `paused` stops resync and push intake. `dispatch_paused` separately controls automatic dispatch and dead-letter reenqueue; its null default preserves existing scheduling behavior. Running reconciles can finish.

## Architecture

The module creates:

1. **Reconciler Service** (via `regional-go-reconciler`):
   - Implements the workqueue service protocol
   - Processes path reconciliation requests
   - Deployed across all configured regions

2. **Cron Job** (periodic reconciliation):
   - Runs on a schedule (configurable in hours)
   - Fetches all files from the repository at HEAD
   - Matches files against path patterns
   - Enqueues matched paths with time-bucketed delays (priority 0)

3. **Push Listener** (event-driven reconciliation):
   - Subscribes to GitHub push events via CloudEvents
   - Compares commits to find changed files
   - Matches changed files against path patterns
   - Enqueues matched paths immediately (priority 100)

## Path Patterns

Path patterns are regular expressions with **exactly one capture group**. The captured portion becomes the path in the resource URL.

**Note:** Patterns are automatically anchored with `^` and `$`, ensuring full-path matching. Do not include these anchors in your patterns.

Examples:
Set these in each entry of `repos`:
```hcl
path_patterns = [
  # Match all files (entire path)
  "(.+)",

  # Match only YAML files (entire path)
  "(.+\\.yaml)",

  # Match files in a specific directory (entire path)
  "(infrastructure/.+)",
]
```

The module will create resource URLs in the format:
```
https://github.com/{owner}/{repo}/blob/{branch}/{captured_path}
```

## Reconciler Implementation

Your reconciler should implement the workqueue protocol. The key will be a GitHub URL to the file path:

```go
import (
    "chainguard.dev/driftlessaf/reconcilers/githubreconciler"
    "chainguard.dev/driftlessaf/workqueue"
)

func (r *Reconciler) Process(ctx context.Context, req *workqueue.ProcessRequest) (*workqueue.ProcessResponse, error) {
    log := clog.FromContext(ctx)

    // Parse the GitHub URL from the key
    res, err := githubreconciler.ParseResource(req.Key)
    if err != nil {
        return nil, err
    }

    log.Infof("Reconciling path: %s in %s/%s", res.Path, res.Owner, res.Repo)

    // Your reconciliation logic here
    // ...

    return &workqueue.ProcessResponse{}, nil
}
```

## Reconciliation Triggers

### Periodic (Cron)
- Runs every `resync_period_hours` per repo in `repos` (1-744 hours)
- Fetches complete repository tree at HEAD
- Uses time-bucketed delays to spread load across the period
- Priority: 0 (normal)

### Push Events
- Triggers on GitHub push events
- Uses `CompareCommits` API to get all changed files
- Handles all merge strategies (merge commits, squash, rebase)
- Priority: 100 (immediate)

## Safe Rollout Process

To safely deploy a new path reconciler, follow these steps:

1. **Initial Deployment** - Deploy with `paused = true` and `deletion_protection = false`:
   ```hcl
   module "my-reconciler" {
     # ... other configuration ...
     paused = true
     deletion_protection = false
   }
   ```

2. **Create Octo STS Identity** - After applying, use the service account's `unique_id` output to create the Octo STS identity in the GitHub organization. This grants the reconciler access to the GitHub API.

3. **Unpause** - Once the Octo STS identity is configured, set `paused = false` and apply:
   ```hcl
   paused = false
   ```

4. **Enable Protection** - After verifying the reconciler works correctly and you're confident you won't need to tear it down quickly, enable deletion protection:
   ```hcl
   deletion_protection = true
   ```

## Variables

See [variables.tf](./variables.tf) for all available configuration options.

Key variables:
- `repos`: List of repositories to monitor, each with `owner`, `repo`, `path_patterns` (regex patterns, each with one capture group), optional `exclude_patterns`, and `resync_period_hours` (how often to run full reconciliation, 1-744)
- `team`: Team label applied to resources
- `octo_sts_identity`: Octo STS identity for GitHub authentication
- `broker`: Map of region to CloudEvents broker topic
- `paused`: Stop resync and push intake
- `dispatch_paused`: Set true to stop automatic workqueue dispatch, false to resume, or leave null to preserve existing scheduling behavior
- `enable_push_listener`: Set false to reconcile only on resync, e.g. when most pushes to matched paths are the reconciler's own writes
- `deletion_protection`: Prevent accidental deletion (disable during initial rollout)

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

## Providers

No providers.

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_authorize-receiver-per-region"></a> [authorize-receiver-per-region](#module\_authorize-receiver-per-region) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_cron"></a> [cron](#module\_cron) | ../../../../public/terraform-infra-common/modules/cron | n/a |
| <a name="module_push-listener"></a> [push-listener](#module\_push-listener) | ../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_push-subscription"></a> [push-subscription](#module\_push-subscription) | ../../../../public/terraform-infra-common/modules/cloudevent-trigger | n/a |
| <a name="module_reconciler"></a> [reconciler](#module\_reconciler) | ../regional-go-reconciler | n/a |

## Resources

No resources.

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_batch-size"></a> [batch-size](#input\_batch-size) | Optional cap on how much work to launch per dispatcher pass. | `number` | `null` | no |
| <a name="input_broker"></a> [broker](#input\_broker) | A map from each of the input region names to the name of the Broker topic in that region. | `map(string)` | n/a | yes |
| <a name="input_claim_window"></a> [claim\_window](#input\_claim\_window) | Long mode only: how long after it starts a job execution keeps claiming keys into its free slots (every claim\_poll, while it still has work in flight) instead of claiming once at startup. "0s" keeps the single pass at startup. Leave room within job\_timeout for a key claimed at the end of the window to finish. | `string` | `"0s"` | no |
| <a name="input_concurrent-work"></a> [concurrent-work](#input\_concurrent-work) | The amount of concurrent work to dispatch at a given time. | `number` | `20` | no |
| <a name="input_containers"></a> [containers](#input\_containers) | The containers to run in the service.  Each container will be run in each region. | <pre>map(object({<br/>    source = object({<br/>      base_image  = optional(string, "cgr.dev/chainguard/git:latest@sha256:3f0d26b94f771fa99a083105ebad14e2386e7860e68d13e5e70ae1fb42629e25")<br/>      working_dir = string<br/>      importpath  = string<br/>      env         = optional(list(string), [])<br/>    })<br/>    args = optional(list(string), [])<br/>    ports = optional(list(object({<br/>      name           = optional(string, "h2c")<br/>      container_port = number<br/>    })), [])<br/>    resources = optional(<br/>      object(<br/>        {<br/>          limits = optional(object(<br/>            {<br/>              cpu    = string<br/>              memory = string<br/>            }<br/>          ), null)<br/>          cpu_idle          = optional(bool)<br/>          startup_cpu_boost = optional(bool, true)<br/>        }<br/>      ),<br/>      {}<br/>    )<br/>    env = optional(list(object({<br/>      name  = string<br/>      value = optional(string)<br/>      value_source = optional(object({<br/>        secret_key_ref = object({<br/>          secret  = string<br/>          version = string<br/>        })<br/>      }), null)<br/>    })), [])<br/>    regional-env = optional(list(object({<br/>      name  = string<br/>      value = map(string)<br/>    })), [])<br/>    regional-cpu-idle = optional(map(bool), {})<br/>    volume_mounts = optional(list(object({<br/>      name       = string<br/>      mount_path = string<br/>    })), [])<br/>    startup_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number, 240)<br/>      period_seconds        = optional(number, 240)<br/>      failure_threshold     = optional(number, 1)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>    liveness_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      timeout_seconds       = optional(number)<br/>      period_seconds        = optional(number)<br/>      failure_threshold     = optional(number)<br/>      http_get = optional(object({<br/>        path = optional(string)<br/>        http_headers = optional(list(object({<br/>          name  = string<br/>          value = string<br/>        })), [])<br/>      }), null)<br/>      grpc = optional(object({<br/>        port    = optional(number)<br/>        service = optional(string)<br/>      }), null)<br/>    }), null)<br/>  }))</pre> | `{}` | no |
| <a name="input_dead_letter_alert_threshold"></a> [dead\_letter\_alert\_threshold](#input\_dead\_letter\_alert\_threshold) | Number of dead-lettered keys above which the alert fires. | `number` | `1` | no |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Whether to enable delete protection for the service. | `bool` | `true` | no |
| <a name="input_dispatch_paused"></a> [dispatch\_paused](#input\_dispatch\_paused) | Controls automatic workqueue dispatch and dead-letter reenqueue. Null preserves existing scheduling behavior; true pauses and false explicitly resumes. | `bool` | `null` | no |
| <a name="input_egress"></a> [egress](#input\_egress) | Which type of egress traffic to send through the VPC.<br/><br/>- ALL\_TRAFFIC sends all traffic through regional VPC network. This should be used if service is not expected to egress to the Internet.<br/>- PRIVATE\_RANGES\_ONLY sends only traffic to private IP addresses through regional VPC network | `string` | `"ALL_TRAFFIC"` | no |
| <a name="input_enable_dead_letter_alerting"></a> [enable\_dead\_letter\_alerting](#input\_enable\_dead\_letter\_alerting) | Whether to enable alerting for dead-lettered keys. | `bool` | `true` | no |
| <a name="input_enable_profiler"></a> [enable\_profiler](#input\_enable\_profiler) | Enable continuous profiling for the service.  This has a small performance impact, which shouldn't matter for production services. | `bool` | `true` | no |
| <a name="input_enable_push_listener"></a> [enable\_push\_listener](#input\_enable\_push\_listener) | Whether to reconcile matched paths as soon as a push changes them. When false, the push listener receives no push events and only the resync cron enqueues paths. | `bool` | `true` | no |
| <a name="input_error_event_ingress"></a> [error\_event\_ingress](#input\_error\_event\_ingress) | Optional CloudEvents ingress for emitting reconciler error events. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_execution_environment"></a> [execution\_environment](#input\_execution\_environment) | The execution environment for the service (options: EXECUTION\_ENVIRONMENT\_GEN1, EXECUTION\_ENVIRONMENT\_GEN2). | `string` | `"EXECUTION_ENVIRONMENT_GEN2"` | no |
| <a name="input_fan_in_region"></a> [fan\_in\_region](#input\_fan\_in\_region) | Optional serving region that receives push events from broker regions without a local listener. Null keeps subscriptions limited to serving regions. Cross-project brokers must grant the deployer pubsub.topics.attachSubscription. | `string` | `null` | no |
| <a name="input_github_app_id"></a> [github\_app\_id](#input\_github\_app\_id) | GitHub App ID. When non-zero, the push listener and resync cron authenticate using the app instead of Octo STS. | `number` | `0` | no |
| <a name="input_github_app_key"></a> [github\_app\_key](#input\_github\_app\_key) | Key URI for the GitHub App private key (e.g. gcpkms://...). Required when github\_app\_id is non-zero. | `string` | `""` | no |
| <a name="input_job_timeout"></a> [job\_timeout](#input\_job\_timeout) | Maximum time allowed for a single long-mode job execution (e.g. "3600s"). Only used when mode is "long". | `string` | `"3600s"` | no |
| <a name="input_labels"></a> [labels](#input\_labels) | Additional labels to add to all resources. | `map(string)` | `{}` | no |
| <a name="input_launch_stage"></a> [launch\_stage](#input\_launch\_stage) | The launch stage of the Cloud Run service (e.g. BETA to leverage features like disk volumes). | `string` | `"GA"` | no |
| <a name="input_max-retry"></a> [max-retry](#input\_max-retry) | The maximum number of times a task will be retried before being moved to the dead-letter queue. Set to 0 for unlimited retries. Defaults to null so the inner workqueue module's default applies. | `number` | `null` | no |
| <a name="input_mode"></a> [mode](#input\_mode) | Reconciler mode. "short" (default) runs a long-lived Cloud Run service for the dispatcher. "long" runs a Cloud Run Job per cron tick, suitable for reconciliations that exceed Cloud Run's request timeout. | `string` | `"short"` | no |
| <a name="input_multi_regional_location"></a> [multi\_regional\_location](#input\_multi\_regional\_location) | The multi-regional location for the global workqueue bucket. Options: US, EU, ASIA. | `string` | `"US"` | no |
| <a name="input_name"></a> [name](#input\_name) | n/a | `string` | n/a | yes |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | The channels to send notifications to. List of channel IDs | `list(string)` | `[]` | no |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_octo_sts_identity"></a> [octo\_sts\_identity](#input\_octo\_sts\_identity) | Octo STS identity for GitHub authentication. Also used as the config file name. | `string` | n/a | yes |
| <a name="input_otel_resources"></a> [otel\_resources](#input\_otel\_resources) | The resource clause for the otel sidecar container. Null inherits the reconciler default. | <pre>object({<br/>    limits = optional(object(<br/>      {<br/>        cpu    = string<br/>        memory = string<br/>      }<br/>    ), null)<br/>    cpu_idle          = optional(bool)<br/>    startup_cpu_boost = optional(bool)<br/>  })</pre> | `null` | no |
| <a name="input_paused"></a> [paused](#input\_paused) | Stops resync and push intake. Workqueue dispatch is controlled separately by dispatch\_paused. | `bool` | `false` | no |
| <a name="input_primary-region"></a> [primary-region](#input\_primary-region) | The primary region to run the cron job in | `string` | n/a | yes |
| <a name="input_product"></a> [product](#input\_product) | The product that this service belongs to. | `string` | `""` | no |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | n/a | `string` | n/a | yes |
| <a name="input_push_listener_trace_sampling_rate"></a> [push\_listener\_trace\_sampling\_rate](#input\_push\_listener\_trace\_sampling\_rate) | Fraction of push listener traces to export to Cloud Trace. Null uses the listener's default. | `number` | `null` | no |
| <a name="input_raw_containers"></a> [raw\_containers](#input\_raw\_containers) | Additional prebuilt containers for the reconciler service in short mode only; keys must not collide with containers. Uses regional-go-service's raw\_containers schema. Images are neither built nor signed by this module; pin trusted images by digest. Sidecars must leave ports empty. The service renderer supports args, resources, env, regional-env, regional-cpu-idle and volume\_mounts for sidecars, but does not apply command, startup\_probe or liveness\_probe, or configure startup dependencies. | <pre>map(object({<br/>    image   = string<br/>    command = optional(list(string), [])<br/>    args    = optional(list(string), [])<br/>    ports = optional(list(object({<br/>      name           = optional(string, "http1")<br/>      container_port = number<br/>    })), [])<br/>    resources = optional(<br/>      object(<br/>        {<br/>          limits = optional(object(<br/>            {<br/>              cpu    = string<br/>              memory = string<br/>            }<br/>          ), null)<br/>          cpu_idle          = optional(bool)<br/>          startup_cpu_boost = optional(bool, true)<br/>        }<br/>      ),<br/>      {}<br/>    )<br/>    env = optional(list(object({<br/>      name  = string<br/>      value = optional(string)<br/>      value_source = optional(object({<br/>        secret_key_ref = object({<br/>          secret  = string<br/>          version = string<br/>        })<br/>      }), null)<br/>    })), [])<br/>    regional-env = optional(list(object({<br/>      name  = string<br/>      value = map(string)<br/>    })), [])<br/>    regional-cpu-idle = optional(map(bool), {})<br/>    volume_mounts = optional(list(object({<br/>      name       = string<br/>      mount_path = string<br/>    })), [])<br/>    startup_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      // GCP Terraform provider defaults differ from Cloud Run defaults.<br/>      // See https://cloud.google.com/run/docs/configuring/healthchecks#tcp-startup-probe<br/>      period_seconds    = optional(number, 240)<br/>      timeout_seconds   = optional(number, 240)<br/>      failure_threshold = optional(number, 1)<br/>      http_get = optional(object({<br/>        path = string<br/>        port = optional(number)<br/>      }), null)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        service = optional(string)<br/>        port    = optional(number)<br/>      }), null)<br/>    }))<br/>    liveness_probe = optional(object({<br/>      initial_delay_seconds = optional(number)<br/>      // GCP Terraform provider defaults differ from Cloud Run defaults.<br/>      // See https://cloud.google.com/run/docs/configuring/healthchecks#tcp-startup-probe<br/>      period_seconds    = optional(number, 240)<br/>      timeout_seconds   = optional(number, 240)<br/>      failure_threshold = optional(number, 1)<br/>      http_get = optional(object({<br/>        path = string<br/>        port = optional(number)<br/>      }), null)<br/>      tcp_socket = optional(object({<br/>        port = optional(number)<br/>      }), null)<br/>      grpc = optional(object({<br/>        service = optional(string)<br/>        port    = optional(number)<br/>      }), null)<br/>    }))<br/>  }))</pre> | `{}` | no |
| <a name="input_regional-concurrent-work"></a> [regional-concurrent-work](#input\_regional-concurrent-work) | Optional cap on concurrent work in each dispatcher region. Defaults to ceil(concurrent-work / number of regions) when unset. Must be a positive integer when set. The global concurrent-work cap also applies. | `number` | `null` | no |
| <a name="input_regional-volumes"></a> [regional-volumes](#input\_regional-volumes) | The volumes to make available to the containers in the service for mounting. | <pre>list(object({<br/>    name = string<br/>    gcs = optional(map(object({<br/>      bucket        = string<br/>      read_only     = optional(bool, true)<br/>      mount_options = optional(list(string), [])<br/>    })), {})<br/>    nfs = optional(map(object({<br/>      server    = string<br/>      path      = string<br/>      read_only = optional(bool, true)<br/>    })), {})<br/>  }))</pre> | `[]` | no |
| <a name="input_regions"></a> [regions](#input\_regions) | A map from region names to a network and subnetwork.  A service will be created in each region configured to egress the specified traffic via the specified subnetwork. | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_repos"></a> [repos](#input\_repos) | Repositories to watch, each with their own path patterns and resync period. | <pre>list(object({<br/>    owner         = string<br/>    repo          = string<br/>    path_patterns = list(string)<br/>    # exclude_patterns: optional list of regex patterns (no capture group required).<br/>    # Anchors ^ and $ are added automatically. A pattern like ".*/testdata/.*" matches<br/>    # any path containing a testdata/ segment, but NOT a root-level testdata/ path<br/>    # (e.g. "testdata/fixture.go") since ^ requires a prefix before the first /.<br/>    # To also exclude root-level testdata, use "(testdata/.*|.*/testdata/.*)".<br/>    exclude_patterns = optional(list(string), [])<br/>    # resync_period_hours: how often this repo's matched paths are reconciled<br/>    # by the resync cron. Must be a positive multiple of resync_floor_hours<br/>    # and at most 744 (31 days).<br/>    resync_period_hours = number<br/>  }))</pre> | n/a | yes |
| <a name="input_request_timeout_seconds"></a> [request\_timeout\_seconds](#input\_request\_timeout\_seconds) | The request timeout for the service in seconds. | `number` | `300` | no |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_resync_floor_hours"></a> [resync\_floor\_hours](#input\_resync\_floor\_hours) | Cron firing cadence and shard size, in hours. This is the minimum granularity for any per-repo resync\_period\_hours; all per-repo periods must be a positive multiple of this value. | `number` | `1` | no |
| <a name="input_scaling"></a> [scaling](#input\_scaling) | The scaling configuration for the service. | <pre>object({<br/>    min_instances                    = optional(number, 0)<br/>    max_instances                    = optional(number, 100)<br/>    max_instance_request_concurrency = optional(number, 1000)<br/>  })</pre> | `{}` | no |
| <a name="input_schedule"></a> [schedule](#input\_schedule) | Long mode only: the unix-cron schedule on which the reconciler job starts an execution in each region. See regional-go-reconciler's schedule for the supported grammar and tradeoff. | `string` | `"* * * * *"` | no |
| <a name="input_service_account"></a> [service\_account](#input\_service\_account) | The service account as which to run the reconciler service. | `string` | n/a | yes |
| <a name="input_slo"></a> [slo](#input\_slo) | Configuration for setting up SLO for the cloud run service | <pre>object({<br/>    enable          = optional(bool, false)<br/>    enable_alerting = optional(bool, false)<br/>    success = optional(object(<br/>      {<br/>        multi_region_goal = optional(number, 0.999)<br/>        per_region_goal   = optional(number, 0.999)<br/>      }<br/>    ), null)<br/>    monitor_gclb = optional(bool, false)<br/>  })</pre> | `{}` | no |
| <a name="input_team"></a> [team](#input\_team) | Team label to apply to resources (replaces deprecated 'squad'). | `string` | n/a | yes |
| <a name="input_trace_event_ingress"></a> [trace\_event\_ingress](#input\_trace\_event\_ingress) | Optional CloudEvents broker for agent-trace emission, forwarded to the underlying reconciler. When set, the reconciler is authorized to publish to the named broker and EVENT\_INGRESS\_URI is populated on the reconciler containers. Set to null to disable. | <pre>object({<br/>    name = string<br/>  })</pre> | `null` | no |
| <a name="input_volumes"></a> [volumes](#input\_volumes) | The volumes to attach to the service. | <pre>list(object({<br/>    name = string<br/>    empty_dir = optional(object({<br/>      medium     = optional(string, "MEMORY")<br/>      size_limit = optional(string, "1Gi")<br/>    }), null)<br/>    csi = optional(object({<br/>      driver = string<br/>      volume_attributes = optional(object({<br/>        bucketName = string<br/>      }), null)<br/>    }), null)<br/>  }))</pre> | `[]` | no |
| <a name="input_workqueue_cpu_idle"></a> [workqueue\_cpu\_idle](#input\_workqueue\_cpu\_idle) | Set to false for a region in order to use instance-based billing for workqueue services (dispatcher and receiver). Defaults to true. To control reconciler cpu\_idle, use the 'regional-cpu-idle' field in the 'containers' variable. | `map(map(bool))` | <pre>{<br/>  "dispatcher": {},<br/>  "receiver": {}<br/>}</pre> | no |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_bucket"></a> [bucket](#output\_bucket) | The name of the GCS bucket backing the workqueue. |
| <a name="output_dispatch_paused"></a> [dispatch\_paused](#output\_dispatch\_paused) | Configured automatic dispatch control; null preserves existing scheduling behavior. |
| <a name="output_push_trigger_targets"></a> [push\_trigger\_targets](#output\_push\_trigger\_targets) | For each push subscription, the broker region and the push listener region that receives its events. |
| <a name="output_receiver"></a> [receiver](#output\_receiver) | The workqueue receiver object for connecting triggers. |
| <a name="output_receiver_uri"></a> [receiver\_uri](#output\_receiver\_uri) | URI of the workqueue receiver in the primary region. service\_account is already allowed to invoke it, so other jobs running as it can enqueue without their own grant. |
<!-- END_TF_DOCS -->
