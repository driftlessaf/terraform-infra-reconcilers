# CloudEvents Workqueue Module

This Terraform module provisions a service that subscribes to CloudEvents from a broker and enqueues work items to a workqueue based on a specified CloudEvent extension attribute.

## Architecture

The module creates a **Subscriber Service** that:
- Subscribes to specific CloudEvent types from a broker (Pub/Sub topic)
- Extracts a workqueue key from a specified CloudEvent extension
- Enqueues work items to a workqueue service for processing

This module is designed to work with `github-events` module, which publishes GitHub webhook events as CloudEvents with extensions like `pullrequesturl` and `issueurl`.

Callers that need to inspect an event before enqueueing can provide
`subscriber_source` with a Go working directory and import path, plus any
`subscriber_extra_env` entries. The replacement command receives the same
workqueue URL, extension key, priority, and delay settings as the default.

A replacement command that works between requests, such as one that refreshes state in the background, can set `cpu_idle` to false for a region so Cloud Run keeps its CPU allocated outside requests there. One that needs another identity's access can set `service_account = { email = ... }`: the subscriber runs as that account, the module creates no account of its own, and the account is granted permission to call the workqueue and, by default, the observability roles. The account may be created in the same apply. Setting it on an existing instance destroys the account the module created. When the account is shared with other services, set `enable_observability_iam = false` in each module that runs as it and grant the observability roles once where the account is managed.

## Key Features

- **Flexible Event Filtering**: Support multiple Knative Trigger-style filters with OR logic
- **Extension-based Routing**: Use any CloudEvent extension as the workqueue key
- **Reliable Delivery**: Built-in retry logic and error handling
- **Cloud-native**: Runs on Cloud Run with automatic scaling

## Setup Instructions

### Step 1: Deploy Prerequisites

You need:
1. A CloudEvent broker (from `cloudevent-broker` module)
2. A workqueue service (from `workqueue` module)
3. A source of CloudEvents (e.g., `github-events` module)

### Step 2: Deploy the CloudEvents Workqueue

```hcl
module "github_pr_processor" {
  source  = "driftlessaf/reconcilers/infra//modules/cloudevents-workqueue"
  version = "~> 1.0"

  project_id            = var.project_id
  name                  = "github-pr-processor"
  regions               = var.regions
  notification_channels = var.notification_channels

  # Subscribe to the broker
  broker = module.cloudevent-broker.broker

  # Subscribe to specific CloudEvent types using filters
  filters = [
    { "type" = "dev.chainguard.github.pull_request" },
    { "type" = "dev.chainguard.github.pull_request_review" },
    { "type" = "dev.chainguard.github.pull_request_review_comment" },
    { "type" = "dev.chainguard.github.issue_comment" },  # For PR comments
  ]

  # Use the pullrequesturl extension as the workqueue key
  extension_key = "pullrequesturl"

  # Send to workqueue
  workqueue = {
    name = module.workqueue.dispatcher.name
  }
}
```

### Step 3: Process Work Items

Implement a workqueue consumer that processes the URLs:

```go
package main

import (
    "context"
    "log"

    "chainguard.dev/driftlessaf/workqueue"
)

func main() {
    ctx := context.Background()

    client, err := workqueue.NewWorkqueueClient(ctx, os.Getenv("WORKQUEUE_SERVICE"))
    if err != nil {
        log.Fatal(err)
    }

    for {
        item, err := client.Dequeue(ctx)
        if err != nil {
            log.Printf("Error dequeuing: %v", err)
            continue
        }

        // item.Key will be the PR URL (e.g., https://github.com/owner/repo/pull/123)
        if err := processPullRequest(ctx, item.Key); err != nil {
            log.Printf("Error processing %s: %v", item.Key, err)
        }
    }
}
```

## Use Cases

### GitHub Pull Request Processing

Subscribe to PR-related events and process them using the PR URL:

```hcl
module "pr_processor" {
  source  = "driftlessaf/reconcilers/infra//modules/cloudevents-workqueue"
  version = "~> 1.0"

  # ... base configuration ...

  # List all PR-related events
  filters = [
    { "type" = "dev.chainguard.github.pull_request" },
    { "type" = "dev.chainguard.github.pull_request_review" },
    { "type" = "dev.chainguard.github.pull_request_review_comment" },
    { "type" = "dev.chainguard.github.check_run" },
    { "type" = "dev.chainguard.github.check_suite" }
  ]

  extension_key = "pullrequesturl"
}
```

### Advanced Filtering Examples

Filter only opened PRs:
```hcl
filters = [
  {
    "type"   = "dev.chainguard.github.pull_request"
    "action" = "opened"
  }
]
```

Filter only merged PRs:
```hcl
filters = [
  {
    "type"   = "dev.chainguard.github.pull_request"
    "action" = "closed"
    "merged" = "true"
  }
]
```

Filter multiple specific event types:
```hcl
filters = [
  { "type" = "dev.chainguard.github.pull_request" },
  { "type" = "dev.chainguard.github.issues" },
  { "type" = "dev.chainguard.github.check_run" },
  { "type" = "dev.chainguard.github.check_suite" }
]
```

### GitHub Issue Processing

Subscribe to issue-related events and process them using the issue URL:

```hcl
module "issue_processor" {
  source  = "driftlessaf/reconcilers/infra//modules/cloudevents-workqueue"
  version = "~> 1.0"

  # ... base configuration ...

  # List all issue-related events
  filters = [
    { "type" = "dev.chainguard.github.issues" },
    { "type" = "dev.chainguard.github.issue_comment" }
  ]

  extension_key = "issueurl"
}
```

### Custom CloudEvents

This module works with any CloudEvents that have the appropriate extension:

```hcl
module "custom_processor" {
  source  = "driftlessaf/reconcilers/infra//modules/cloudevents-workqueue"
  version = "~> 1.0"

  # ... base configuration ...

  # List specific user events
  filters = [
    { "type" = "com.example.user.created" },
    { "type" = "com.example.user.updated" },
    { "type" = "com.example.user.deleted" }
  ]

  # Use a custom extension
  extension_key = "userid"
}
```

## How It Works

1. **Event Reception**: The subscriber service receives CloudEvents via HTTP POST from Pub/Sub
2. **Extension Extraction**: The service looks for the specified extension in the CloudEvent
3. **Workqueue Enqueue**: If the extension exists and has a non-empty string value, it's enqueued
4. **Error Handling**:
   - Missing or invalid extensions are logged and acknowledged (no retry)
   - Workqueue errors trigger retries via Pub/Sub redelivery

<!-- BEGIN_TF_DOCS -->
## Requirements

| Name | Version |
| ---- | ------- |
| <a name="requirement_terraform"></a> [terraform](#requirement\_terraform) | >= 1.9 |
| <a name="requirement_google"></a> [google](#requirement\_google) | >= 8.7.0 |

## Providers

| Name | Version |
| ---- | ------- |
| <a name="provider_google"></a> [google](#provider\_google) | >= 8.7.0 |

## Modules

| Name | Source | Version |
| ---- | ------ | ------- |
| <a name="module_subscriber"></a> [subscriber](#module\_subscriber) | ../../../../public/terraform-infra-common/modules/regional-go-service | n/a |
| <a name="module_subscriber-calls-workqueue"></a> [subscriber-calls-workqueue](#module\_subscriber-calls-workqueue) | ../../../../public/terraform-infra-common/modules/authorize-private-service | n/a |
| <a name="module_subscriber-name"></a> [subscriber-name](#module\_subscriber-name) | ../../../../public/terraform-infra-common/modules/limited-concat | n/a |
| <a name="module_trigger"></a> [trigger](#module\_trigger) | ../../../../public/terraform-infra-common/modules/cloudevent-trigger | n/a |

## Resources

| Name | Type |
| ---- | ---- |
| [google_service_account.subscriber](https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/service_account) | resource |

## Inputs

| Name | Description | Type | Default | Required |
| ---- | ----------- | ---- | ------- | :------: |
| <a name="input_ack_deadline_seconds"></a> [ack\_deadline\_seconds](#input\_ack\_deadline\_seconds) | The deadline for acking a message. | `number` | `300` | no |
| <a name="input_alert_on_dead_letter"></a> [alert\_on\_dead\_letter](#input\_alert\_on\_dead\_letter) | Create each trigger's dead-letter alert, which fires through notification\_channels on the first event its subscription dead-letters after max\_delivery\_attempts. That covers events the subscriber rejected and events Pub/Sub could not deliver, such as while the subscriber was unreachable. | `bool` | `false` | no |
| <a name="input_broker"></a> [broker](#input\_broker) | A map from each of the input region names to the name of the Broker topic in that region. | `map(string)` | n/a | yes |
| <a name="input_cpu_idle"></a> [cpu\_idle](#input\_cpu\_idle) | A map of region names to cpu\_idle settings for the subscriber service. When true, the default, Cloud Run allocates CPU only while a request is served (request-based billing). Set false for a region when a replacement subscriber works between requests, such as refreshing state in the background; Cloud Run then bills each instance there for its whole lifetime. | `map(bool)` | `{}` | no |
| <a name="input_dead_letter_alert_documentation"></a> [dead\_letter\_alert\_documentation](#input\_dead\_letter\_alert\_documentation) | Markdown attached to every trigger's dead-letter alert when alert\_on\_dead\_letter is set. Empty attaches none. | `string` | `""` | no |
| <a name="input_delay_seconds"></a> [delay\_seconds](#input\_delay\_seconds) | Minimum delay (in seconds) before an enqueued key becomes eligible for processing, so bursts of events for the same key coalesce into ~one reconcile per window. 0 disables it. | `number` | `0` | no |
| <a name="input_deletion_protection"></a> [deletion\_protection](#input\_deletion\_protection) | Whether to enable deletion protection for resources | `bool` | `true` | no |
| <a name="input_drop_shared_types"></a> [drop\_shared\_types](#input\_drop\_shared\_types) | ce-types whose shared-broker triggers to remove once the broker ingress routes<br/>them to dedicated topics, where the `extra_brokers` triggers receive them. Only<br/>a trigger whose filter `type` equals a listed type is removed; untyped and<br/>prefix-matched triggers keep their shared subscription, and every other trigger<br/>keeps its address and name. Each removed trigger's region must have that type's<br/>topic in `extra_brokers`.<br/><br/>Removing a trigger destroys its shared push subscription and its dead-letter<br/>topic and subscription, discarding anything still in backlog or dead letters.<br/>Cut over in separate applies:<br/>1. Set `extra_brokers` and apply, so the dedicated triggers exist.<br/>2. Route the type to its dedicated topics at the broker ingress and apply.<br/>3. Wait until the shared subscription's backlog and dead letters are empty.<br/>4. Set `drop_shared_types` and apply.<br/>Reverse the order to roll back: clear `drop_shared_types` and apply before<br/>routing the type back to the shared topic. Callers should gate this input on<br/>the broker's cleanup state (for example a prereqs output listing types whose<br/>route and drop\_shared are both set) so it cannot apply before step 3. | `set(string)` | `[]` | no |
| <a name="input_enable_observability_iam"></a> [enable\_observability\_iam](#input\_enable\_observability\_iam) | Whether the module grants the subscriber's service account the observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent, or observability\_role) on the project. Set false when service\_account names an account whose grants the caller manages itself, such as one shared with other services, where per-service grants would create overlapping non-authoritative IAM members that revoke each other on destroy. | `bool` | `true` | no |
| <a name="input_extension_key"></a> [extension\_key](#input\_extension\_key) | The CloudEvent extension attribute to use as the workqueue key (e.g., pullrequesturl or issueurl) | `string` | n/a | yes |
| <a name="input_extra_brokers"></a> [extra\_brokers](#input\_extra\_brokers) | Additional broker topics, keyed by ce-type then region, such as entries from<br/>the cloudevent-broker `dedicated` output. Each trigger whose type clauses can<br/>match a listed type (its filter `type` is that type or unset, any `type` prefix<br/>matches it, and `filter_not` does not exclude it) gets a parallel trigger on<br/>that type's topic in its region, with the same filter clauses and subscriber. The shared-broker triggers stay, so delivery continues on<br/>whichever topic the broker ingress publishes the type to. Each parallel<br/>subscription is billed for its topic's full volume, so list only types this<br/>subscriber consumes. Regions not in `regions` are ignored unless<br/>`fan_in_region` is set.<br/><br/>  extra\_brokers = {<br/>    "dev.chainguard.github.check\_run" = {<br/>      "us-east4" = "enforce-prod-ingress-dev-chainguard-github-check\_run-us-east4"<br/>    }<br/>  } | `map(map(string))` | `{}` | no |
| <a name="input_fan_in_region"></a> [fan\_in\_region](#input\_fan\_in\_region) | A region in `regions` whose subscriber receives the events published in<br/>`broker` and `extra_brokers` regions that are not in `regions`. By default<br/>those regions get no triggers, and events published there never reach this<br/>subscriber. Set it when the subscriber runs in fewer regions than the broker<br/>publishes to, for example a single-region project reading a three-region<br/>broker in another project:<br/><br/>  regions       = { "us-central1" = { ... } }<br/>  fan\_in\_region = "us-central1"<br/>  broker = {<br/>    for r in ["us-central1", "us-east4", "us-west1"] :<br/>    r => "projects/<broker-project>/topics/<broker>-${r}"<br/>  }<br/><br/>A broker in another project must grant this project's deployer<br/>`pubsub.topics.attachSubscription` on each topic. The added triggers are named<br/>by their broker region, so setting this input only adds triggers and leaves<br/>every existing trigger as it is. | `string` | `null` | no |
| <a name="input_filter_not"></a> [filter\_not](#input\_filter\_not) | Negative-equality clauses AND-composed with each per-trigger positive<br/>filter from `filters` (i.e. layered on top of every trigger this module<br/>creates, not a separate trigger of their own). Each entry produces a<br/>`NOT attributes.ce-<key>="<value>"` clause. Use a list (not a map) so<br/>the same key can appear multiple times — e.g. to skip events from<br/>several authors:<br/><br/>  filter\_not = [<br/>    { key = "authorid", value = "user-uuid-1" },<br/>    { key = "authorid", value = "user-uuid-2" },<br/>  ] | <pre>list(object({<br/>    key   = string<br/>    value = string<br/>  }))</pre> | `[]` | no |
| <a name="input_filter_prefix"></a> [filter\_prefix](#input\_filter\_prefix) | Knative Trigger-style prefix clauses AND-composed with each per-trigger<br/>positive filter from `filters`. Each entry produces a<br/>`hasPrefix(attributes.ce-<key>, "<value>")` clause. For example, to<br/>receive only PRs on branches a reconciler owns (its PR branches are named<br/>"<identity>/..."):<br/><br/>  filter\_prefix = { headbranch = "my-reconciler/" } | `map(string)` | `{}` | no |
| <a name="input_filter_prefixes"></a> [filter\_prefixes](#input\_filter\_prefixes) | Alternative to `filter_prefix` for matching any one of several prefix sets.<br/>A Pub/Sub filter AND-composes its clauses, so prefixes that should match as<br/>an OR cannot share a trigger; each entry here gets its own trigger per<br/>positive filter from `filters`. Use this to serve more than one branch<br/>namespace from a single reconciler:<br/><br/>  filter\_prefixes = [<br/>    { headbranch = "my-reconciler/" },<br/>    { headbranch = "other-reconciler/" },<br/>  ]<br/><br/>Mutually exclusive with `filter_prefix`. | `list(map(string))` | `[]` | no |
| <a name="input_filters"></a> [filters](#input\_filters) | A list of Knative Trigger-style filters over cloud event attributes.<br/><br/>Each filter is a map of attribute key-value pairs that must match exactly.<br/>Multiple filters are combined with OR logic (any filter can match).<br/><br/>Examples:<br/>  # Single event type<br/>  filters = [<br/>    { "type" = "dev.chainguard.github.pull\_request" }<br/>  ]<br/><br/>  # Multiple event types<br/>  filters = [<br/>    { "type" = "dev.chainguard.github.pull\_request" },<br/>    { "type" = "dev.chainguard.github.pull\_request\_review" }<br/>  ]<br/><br/>  # Filter by type and action<br/>  filters = [<br/>    {<br/>      "type"   = "dev.chainguard.github.pull\_request"<br/>      "action" = "opened"<br/>    }<br/>  ] | `list(map(string))` | `[]` | no |
| <a name="input_max_delivery_attempts"></a> [max\_delivery\_attempts](#input\_max\_delivery\_attempts) | The maximum number of delivery attempts for any event. | `number` | `20` | no |
| <a name="input_maximum_backoff"></a> [maximum\_backoff](#input\_maximum\_backoff) | The maximum delay between consecutive deliveries of a given message. | `number` | `600` | no |
| <a name="input_minimum_backoff"></a> [minimum\_backoff](#input\_minimum\_backoff) | The minimum delay between consecutive deliveries of a given message. | `number` | `10` | no |
| <a name="input_name"></a> [name](#input\_name) | The base name for resources | `string` | n/a | yes |
| <a name="input_notification_channels"></a> [notification\_channels](#input\_notification\_channels) | List of notification channels for alerts | `list(string)` | n/a | yes |
| <a name="input_observability_role"></a> [observability\_role](#input\_observability\_role) | Fully-qualified id of a single role (e.g. from the observability-role module) to grant the service account in place of the three built-in observability roles (monitoring.metricWriter, cloudtrace.agent, cloudprofiler.agent). Collapsing to one role keeps large projects under the 1,500-member IAM policy limit. | `string` | `null` | no |
| <a name="input_priority"></a> [priority](#input\_priority) | Priority for workqueue items (higher values = higher priority) | `number` | `0` | no |
| <a name="input_product"></a> [product](#input\_product) | Product label to apply to the service. | `string` | `"unknown"` | no |
| <a name="input_project_id"></a> [project\_id](#input\_project\_id) | The GCP project ID | `string` | n/a | yes |
| <a name="input_project_number"></a> [project\_number](#input\_project\_number) | Optional project number of project\_id, used to build tag binding parents. When<br/>set, the module does not read the google\_project data source. Pass it when a<br/>caller uses a module-level depends\_on, which would otherwise defer the data<br/>source to apply and force every tag binding to be replaced. Must be known at<br/>plan time (for example the number of an existing project read from a<br/>`google_project` data source with no `depends_on`); leave it unset when the<br/>project is created in the same apply. | `string` | `null` | no |
| <a name="input_regions"></a> [regions](#input\_regions) | A map of regions to launch services in (see regional-go-service module for format) | <pre>map(object({<br/>    network = string<br/>    subnet  = string<br/>  }))</pre> | n/a | yes |
| <a name="input_resource_manager_tags"></a> [resource\_manager\_tags](#input\_resource\_manager\_tags) | Resource Manager tags to bind to this module's taggable resources, as tagKeys/<id> => tagValues/<id>. | `map(string)` | `{}` | no |
| <a name="input_scaling"></a> [scaling](#input\_scaling) | Scaling of the subscriber service, passed to regional-go-service. Bound max\_instances (and service\_max\_instances, which bounds every revision receiving traffic combined) when a replacement subscriber holds per-instance resources such as database connections. | <pre>object({<br/>    min_instances                    = optional(number, 0)<br/>    max_instances                    = optional(number, 100)<br/>    service_max_instances            = optional(number)<br/>    max_instance_request_concurrency = optional(number)<br/>  })</pre> | `{}` | no |
| <a name="input_service_account"></a> [service\_account](#input\_service\_account) | A service account to run the subscriber service as, given by its email. The<br/>module then creates no account of its own, and grants this one permission to<br/>call the workqueue and, unless enable\_observability\_iam is false, the<br/>observability roles. Leave unset to have the module create one.<br/><br/>The email is wrapped in an object so that whether it is set is known at plan<br/>even when the email is not, as for an account created in the same apply:<br/><br/>  service\_account = { email = google\_service\_account.mirror.email }<br/><br/>Setting it on an existing instance destroys the account the module created.<br/>Grants other configuration builds from the subscriber\_service\_account output<br/>move to the given account; grants that name the old email directly are left<br/>pointing at a deleted account. | <pre>object({<br/>    email = string<br/>  })</pre> | `null` | no |
| <a name="input_subscriber_extra_env"></a> [subscriber\_extra\_env](#input\_subscriber\_extra\_env) | Additional environment variables for a replacement subscriber command. | <pre>list(object({<br/>    name  = string<br/>    value = string<br/>  }))</pre> | `[]` | no |
| <a name="input_subscriber_source"></a> [subscriber\_source](#input\_subscriber\_source) | Optional replacement Go command for the subscriber service, with a working directory and import path. | <pre>object({<br/>    working_dir = string<br/>    importpath  = string<br/>  })</pre> | `null` | no |
| <a name="input_team"></a> [team](#input\_team) | Team label to apply to resources (replaces deprecated 'squad'). | `string` | n/a | yes |
| <a name="input_workqueue"></a> [workqueue](#input\_workqueue) | The workqueue to send events to | <pre>object({<br/>    name = string<br/>  })</pre> | n/a | yes |

## Outputs

| Name | Description |
| ---- | ----------- |
| <a name="output_dead_letter_alerts"></a> [dead\_letter\_alerts](#output\_dead\_letter\_alerts) | For each trigger key, its dead-letter alert's display name and documentation, or null when alert\_on\_dead\_letter is false. |
| <a name="output_product_env"></a> [product\_env](#output\_product\_env) | Rendered CHAINGUARD\_PRODUCT for the subscriber, keyed by region. |
| <a name="output_subscriber"></a> [subscriber](#output\_subscriber) | n/a |
| <a name="output_subscriber_deletion_protection"></a> [subscriber\_deletion\_protection](#output\_subscriber\_deletion\_protection) | Configured deletion protection for the subscriber services. |
| <a name="output_subscriber_service_account"></a> [subscriber\_service\_account](#output\_subscriber\_service\_account) | Subscriber service account for read grants on caller-owned state: service\_account.email when set, otherwise the account the module creates. |
| <a name="output_tag_bindings"></a> [tag\_bindings](#output\_tag\_bindings) | Subscriber Cloud Run tag binding parents, values and locations, keyed by region/tag key. |
| <a name="output_trigger_prefixes"></a> [trigger\_prefixes](#output\_trigger\_prefixes) | For each trigger key, the prefix filters passed to the trigger. Keys match trigger\_targets. |
| <a name="output_trigger_targets"></a> [trigger\_targets](#output\_trigger\_targets) | For each trigger key, the broker region whose topic it subscribes to and the subscriber region it pushes to. They differ only for regions fanned in to fan\_in\_region. |
<!-- END_TF_DOCS -->
