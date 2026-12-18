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

## Moving an existing queue's dispatcher to its own account

On a new queue, `dedicated_dispatcher_service_account = true` needs nothing more.

On a queue that already exists, the opt-in apply would revoke grants that `var.service_account` still needs.
- The dispatcher and the reconciler each record the same observability members for `var.service_account`. Destroying the dispatcher's copies removes the binding that the reconciler's copies still record.
- The dispatcher's `run.invoker` and queue-bucket grants move to the new account. Cloud Run can keep serving the old revision, which runs as `var.service_account`, until the new one is ready, or for longer if the service's traffic is pinned.

So hand those entries over first: forget them without deleting them, apply, move traffic once the new revision works, and remove what is left by hand once nothing else uses it. Run every command from the caller's root, and paste each block as one command. A saved plan holds the configuration's inputs and prior state, secrets included, and a Cloud Run or Scheduler export can hold plaintext environment values, so every block that saves one does so in a `mktemp -d` directory, which only you can read, and an `EXIT` trap removes it however the block ends. Each such block runs in a subshell with `set -o pipefail`, so a pipe fails when any command in it fails, not only the last, and its commands are joined by `&&`, so nothing runs after a failure. `<checker dir>` is the directory holding this module's source, which has the check scripts; `<module>` is the queue's module address in the caller's configuration, such as `module.my-queue`.

1. **Create the account.** Set the input, then create only the dispatcher's account, so the opt-in's plan in step 3 names it by an email in state. Until the account exists its email is unknown at plan, and so is every dispatcher's account, and the check can't tell that account from another the plan creates; it refuses such a plan. Save the targeted plan and check it before applying it:
   ```sh
   (
     set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
     terraform plan -out="$plans/account.tfplan" -target=<account address> &&
     terraform show -json "$plans/account.tfplan" >"$plans/account.json" &&
     python3 <checker dir>/check_dispatcher_handoff.py <"$plans/account.json" --create-account --module=<module> &&
     terraform apply "$plans/account.tfplan"
   )
   ```
   When the check refuses the plan (exit 3) the apply never runs. The check reads the plan's JSON from the same private directory, and runs only when `terraform show` succeeded, so output a failing `show` printed is never checked. `<account address>` is `<module>.google_service_account.dispatcher[0]` quoted for the shell as one argument (`shlex.quote`), as the check prints it when it refuses a plan for want of this step; `<module>` is this queue's module address, quoted the same way. `-target` also plans every resource the account depends on, including whatever the module call's `depends_on` names, so a targeted apply can write a pending change outside the account, such as a `google_project_default_service_accounts` create that disables the account the reconciler and the serving dispatcher run as, before step 3 checks anything. With `--create-account` the check exits 0 only when the plan's writes are this account's create and the create of its ID suffix, `<module>.random_string.dispatcher[0]`, which the account's `account_id` reads and which writes nothing outside state (reads and no-ops pass). It exits 3 otherwise, listing each other write. It also exits 3 when the plan invokes an action, planned or deferred (`action_invocations`, `deferred_action_invocations`), or defers a change (`deferred_changes`): `-target` keeps an action a lifecycle trigger on the account invokes, such as an `after_create`, and the action's provider operation shows as no resource change. In either case, apply that change separately, before the handoff, then plan step 1 again. Apply only the saved plan that passed.
2. **Pin the working revision.** In each region, pin the dispatcher, `<name>-wq-dsp`, to the revision serving now, so the apply's new revision, which runs as the new account, takes no traffic until step 6 has checked it. The module leaves the traffic split to Cloud Run (regional-go-service's `manage_traffic` is off), so the pin survives the apply:
   ```sh
   ( set -o pipefail && gcloud run services describe <name>-wq-dsp --project=<project> --region=<region> --format=json |
       python3 <checker dir>/check_dispatcher_cutover.py serving ) &&   # prints the serving revision
   gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> \
     --to-revisions=<serving revision>=100
   ```
   `serving` counts only the traffic targets with a positive share. A tag with no share, such as one a failed or interrupted canary left, gets none of the service URL's traffic, so it is never chosen, wherever it sits in the list. When one revision serves all the traffic, it prints that revision (exit 0). When the traffic is split between revisions, it lists them with their shares and exits 3: choose the one you trust and run it again with `--revision=<that revision>`, which it accepts (exit 0) only when that revision has a positive share. It also exits 3 when nothing has a positive share or the status lags the spec. Pin only the revision it printed.
3. **Plan the opt-in and check the plan.** Plan the whole configuration (no `-target`) and check the saved plan. This step applies nothing:
   ```sh
   (
     set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
     terraform plan -out="$plans/handoff.tfplan" &&
     terraform show -json "$plans/handoff.tfplan" >"$plans/handoff.json" &&
     python3 <checker dir>/check_dispatcher_handoff.py <"$plans/handoff.json" --account=<var.service_account> --module=<module> \
       --record=detached.json
   )
   ```
   `--module` is the address of this queue's module call in the plan, such as `module.my-queue`. First the check confirms the plan is this queue's opt-in: complete, with this module's reconciler service running as `--account` and its dispatcher service moving from that account to the one the module creates. Otherwise it exits 4: a wrong `--account` or `--module`, or a targeted plan, would show nothing revoked without proving anything. It exits 3 when the plan deletes or replaces a resource a grant of `--account` is on, such as the queue bucket after its writer entry is forgotten (a `-replace`, or a removed queue): deleting it drops the grant whatever its IAM entries plan, and the bucket's `force_destroy` deletes the queued work with it. The same holds for a Pub/Sub subscription, an Artifact Registry repository or a BigQuery dataset or table that a grant names, or that holds what a grant names, such as a dataset over a table grant, even when the IAM entry plans no change. Any other resource the plan deletes or replaces, other than an IAM entry, also exits 3 while the account holds a grant, because the check can't tell its scope apart from theirs: apply that deletion separately, before or after the handoff. It also exits 3 on a change that leaves the grants listed but stops IAM honouring them: disabling or deleting `--account` itself, or deleting a custom role, disabling it, removing permissions from it or leaving its permissions unknown. A custom role is not an IAM entry, so the IAM-entry exemption doesn't cover it. Creating, updating or replacing a `google_iam_deny_policy` also exits 3: the check reads no deny rule, so it can't prove the account keeps access. Deleting a deny policy only widens access and passes. Any write to a principal access boundary policy or one of its policy bindings exits 3, a delete included: the account is eligible for what the union of its boundaries allows, so dropping the one that covers the queue's project can cut the pinned dispatcher off. Apply such a change separately, before or after the handoff. Any create, update or delete outside `--module` exits 3 as well: the handoff plan writes only the queue's own resources, because a provider operation elsewhere can disable or narrow the account in ways no grant shows (creating a `google_project_default_service_accounts` with `action = "DISABLE"` disables the project's default accounts), so apply such a change separately. A no-op, read or forget outside the module passes. With `--module=.` the module's own resources are those this module declares, so a write to anything else in the root, such as a `google_project_default_service_accounts`, exits 3 too. A plan that invokes an action, planned or deferred, or defers a change exits 3 too, since an action's provider operation shows as no resource change. Updating or deleting a `google_cloud_identity_group_membership` or `google_cloud_identity_group` exits 3 too, a membership given an expiry in place included: a group's grant stays listed while the account's membership ends, and no plan shows which groups hold the account. Creating a membership passes. It also exits 3 when a policy's `policy_data` has two keys, or a key and a policy field, that differ only in case, such as `Bindings` after `bindings`: the provider matches keys ignoring case and writes the last match, which need not be the list the check read. It also exits 3 when the plan deletes or replaces a `google_project` whose `deletion_policy` is not `ABANDON`, or a `google_project_service` with `disable_on_destroy` set, even when no entry inside it plans a change: the queue, the dispatcher and its target can sit in that project and keep its ID through another input, and a bucket's grants name no project to tell them apart. It also exits 3 when the plan changes a `google_project`'s `folder_id` or `org_id`, or a `google_folder`'s `parent`, or leaves one unknown at plan: the move deletes nothing, but IAM stops inheriting the old parent's grants, such as a folder-level `roles/secretmanager.secretAccessor` the reconciler reads a secret through. Move it separately, before or after the handoff. It also exits 4 when the plan deletes or replaces a dispatcher service (a `-replace`, or a region removed): that service holds step 2's traffic pin, and deleting it would serve the new revision before step 6 has probed it. It then lists every entry whose planned change revokes a grant of `var.service_account`, by the address state holds it at, which covers entries from before this module's `count` and `moved` blocks. It tells you to forget them (exit 1) only when every one is that module's dispatcher entry:
   - its observability members (`metrics-writer`, `trace-writer` and `profiler-writer`, or `observability` with `var.observability_role`);
   - `authorize-calls` under `dispatcher-calls-target` and `dispatcher-calls-error-broker`;
   - its queue-bucket writer grant (`queue-writers["extra-<n>"]`).

   With exit 1 it also writes each listed grant (its resource, role and condition) and the dispatcher account's email to `detached.json`. Keep that file until step 7: step 5 needs it. Without `--record`, or when it can't write the file, it exits 2 and tells you to forget nothing: once forgotten, a grant is in no state, and only the record carries it into later plans. Step 5 refuses a record written for another dispatcher account, as an earlier attempt's would be. The handoff has one record, which only grows: the check refuses (exit 2) a record named through a symbolic link or with more than one hard link, `--record` and `--detached` naming different files, and `--record` over an existing file that `--detached` doesn't also name, so no copy that leaves out grants an earlier run listed can stand in for it. A run without `--detached` is a first run, and a first opt-in always revokes both the queue-bucket writer grant and `authorize-calls` under `dispatcher-calls-target`; when the plan revokes others but not those two, an earlier run already forgot one, so the check exits 2 and asks for that run's record. The record is trusted state, like the saved plan: keep it at the same path, as the only copy, until step 7, and don't edit, copy or link it.

   Each listed entry is marked for step 7: keep the live grant, when another address in the plan still holds the same grant (the reconciler's observability members, or another queue in this state that shares the account and error broker), or else a candidate to remove by hand. A queue in another workspace is outside the plan, so a candidate may still be in use there.

   If anything else is revoked, or a grant's planned fields are unknown, it exits 3 and lists nothing to forget. That covers the module's own reconciler service (`<module>.module.reconciler[0].module.this`), a grant the caller declares, and another queue's entries. It also covers an IAM binding or policy that the plan creates, updates or deletes and that drops a grant the account holds on the same resource at any address, as the provider writes it. Deleting a binding removes its role under its condition whatever members its prior state lists, which a plan made with `-refresh=false` can leave stale, and deleting a policy writes an empty one. A replacement is two writes, in either order, and its delete drops the grant even when its create lists the account again: a failed create would leave it dropped. A binding replaces the members of its role under its condition, and a policy every binding on its resource, so a policy that keeps the account only under a condition still drops its unconditional grant. Writing it revokes the grant even when the entry that records the grant plans no change. A `google_bigquery_dataset` whose access list the plan creates or changes is such a write too: the provider writes the list whole, so an update that removes the `READER` entry whose `user_by_email` or `iam_member` is the account drops its grant, even when another reader stays and nothing is deleted, and so does a list that leaves out a grant a `google_bigquery_dataset_iam_member` holds on that dataset. `READER`, `WRITER` and `OWNER` count as `roles/bigquery.dataViewer`, `dataEditor` and `dataOwner`. An update that leaves the list as it is writes nothing. The account may also read a dataset through a `group_by_email`, `domain` or `special_group` entry, or an `iam_member` naming a group or principal set, and no plan shows who belongs to one. So an update that removes or changes such an entry, or a delete of a dataset that has one, also exits 3, even when another reader stays. The same holds for any IAM member, binding or policy, on any resource, that the plan writes so as to remove a `group:`, `domain:`, `principalSet:` or other multi-identity member: deleting a `google_bigquery_dataset_iam_binding` whose only member is a group removes its role from the dataset's access list, and the account may read the dataset only through that group. Any other binding or policy write exits 3 too, unless it is an update that keeps every member its prior state lists: a create, a delete or a replacement replaces whatever the resource holds now, which the plan doesn't show, and a group or principal set can hold the account's grant there. That includes a write whose resource is unknown at plan, since a computed name can resolve to an existing resource at apply. Apply such a change separately, before or after the handoff. Resources compare by canonical name, so `projects/p` and `p`, or a service's full name and its parts, are one resource. A resource the check can't tell apart from one the account holds a grant on, such as a project named by number, and two writes that decide the same grant, also exit 3. Stop there: forgetting one would leave its grant live with no resource left to revoke it. Change the plan so it revokes only the dispatcher's entries, then run the check again.
4. **Forget the listed entries** without deleting them: run the `terraform state rm <address>` lines step 3 printed, one at a time, in the order printed. Each address is shell-quoted, so a caller's `for_each` key holding quotes or shell syntax stays one argument. The queue-bucket writer grant and the target's `authorize-calls` come first. Then a forget interrupted at any point has removed one of them, and a retry without the record exits 2 at step 3 instead of writing a record that leaves out what was already forgotten. Forgetting in another order defeats that check: the plan can't show which entries an earlier run forgot. The order is safe only with one queue-writer entry, so step 3 refuses (exit 2) a first run that revokes more than one, as listing the account twice in `additional_bucket_members` would.
5. **Plan again, check it, and apply it.** Plan as in step 3, but give the check the record step 3 wrote in place of `--record`, and apply the plan it checked only when it passes:
   ```sh
   (
     set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
     terraform plan -out="$plans/handoff.tfplan" &&
     terraform show -json "$plans/handoff.tfplan" >"$plans/handoff.json" &&
     python3 <checker dir>/check_dispatcher_handoff.py <"$plans/handoff.json" --account=<var.service_account> --module=<module> \
       --detached=detached.json &&
     terraform apply "$plans/handoff.tfplan"
   )
   ```
   The forgotten entries' grants are still live, and the pinned revision dispatches through them until step 6, but no plan shows them any more. So the check reads them from the record and refuses (exit 3) a plan that writes an IAM binding or policy dropping one, such as a `google_storage_bucket_iam_binding` on the queue bucket that lists only the new account, or the delete of a binding for the forgotten grant's role on that bucket. Every refusal step 3 describes applies here too, such as a `google_bigquery_dataset` update whose access list drops the account's `READER` entry. Without `--detached`, a plan that revokes nothing exits 4. If the check lists more entries to forget (exit 1), pass `--record=detached.json` as well, the same file, which the check then rewrites with every grant it already held plus the new ones; forget them and plan again. Repeat until it prints `no grant of ... is revoked` (exit 0): only then does the block apply, and only the saved plan that passed the check. Keep `detached.json` itself in the checkout until step 7, and pass `--detached` on every plan you check until step 6 has moved all traffic.

   Each dispatcher revision that runs as the new account is created after that account's queue-bucket grant. Creating a grant is not the same as its taking effect, though: IAM can take several minutes to apply it. So the new revision serves nothing yet; step 6 moves traffic once it has been seen to work.

   If the apply fails partway, state keeps what it created, such as the new account and the regions that already moved. Plan and check again: the check accepts the account already in state, at this module's address, and regions already running as it. Every other region must still move from `--account` to it.
6. **Probe the new revision, then move traffic.** The dispatcher answers 200 even when a callback fails: it logs a warning and requeues the key. So a canary that reads only failed requests passes a revision that can't invoke the reconciler. Instead, keep normal traffic pinned and let the new revision dispatch on its own URL, then require proof in its log that its callbacks reached the reconciler and succeeded. In each region, at least 10 minutes after the apply:
   1. Tag the new revision. A tag gives it its own URL and no share of normal traffic. An interrupted probe can leave the cron job enabled on the `handoff` URL, and moving the tag to another revision would send that job's next pass, with real keys, to it before anything checked it. So the tag moves only after the preflight of step 6.2 confirms the job calls the dispatcher's own URL:
      ```sh
      ( set -o pipefail && gcloud scheduler jobs describe <name>-wq-<region> --project=<project> --location=<region> --format=json |
          python3 <checker dir>/check_dispatcher_cutover.py preflight >/dev/null ) &&
      gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> \
        --update-tags=handoff=<new revision> &&
      ( set -o pipefail && gcloud run services describe <name>-wq-dsp --project=<project> --region=<region> --format=json |
          jq -r '.status.traffic[] | select(.tag == "handoff") | .url' )   # the tag URL
      ```
      When the preflight exits 3, nothing is tagged: follow step 6.2's directions for its message, restoring a job left on another URL with the URL it names, and run this block again once it passes.
   2. Point the queue's own cron job, `<name>-wq-<region>`, at the tag URL, so the cron that dispatches the queue every minute calls the new revision instead. The probe is that job and nothing else, so it stays under the queue's pause control: pausing the queue, with `paused = true` or by pausing the cron job, pauses the probe as well, and a Terraform apply puts the job back on the dispatcher's own URL. First check that the queue dispatches on its own:
      ```sh
      ( set -o pipefail && gcloud scheduler jobs describe <name>-wq-<region> --project=<project> --location=<region> --format=json |
          python3 <checker dir>/check_dispatcher_cutover.py preflight )   # prints the URL to restore
      ```
      It exits 0 and prints the job's URL only when the job is `ENABLED` and calls the dispatcher's own URL, its OIDC audience. The check reads the job's URL before its state. A job left on another URL, as an interrupted probe leaves it, exits 3 and names the URL to restore, paused or not: keep the tag, point the job back with `gcloud scheduler jobs update http <name>-wq-<region> --project=<project> --location=<region> --uri=<that URL>`, which leaves a paused job paused, and run the preflight again. A paused job resumed while it still calls the tag URL would call a removed tag and stop dispatching keys whose time has come. A queue paused with `paused = true`, or by pausing its cron job, on the dispatcher's own URL exits 3: its keys must not be dispatched, so stop here. Remove the tag only once the job is confirmed back on the dispatcher's own URL:
      ```sh
      ( set -o pipefail && gcloud scheduler jobs describe <name>-wq-<region> --project=<project> --location=<region> --format=json |
          python3 <checker dir>/check_dispatcher_cutover.py restored ) &&
        gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> --remove-tags=handoff
      ```
      `restored` exits 0 when the job calls its OIDC audience, the dispatcher's own URL, whatever its state, and 3 when it calls another URL: then restore the job as above and run the block again. Keep the pin and every old grant, and leave steps 6 and 7 undone until the queue's owner resumes the queue; then start step 6 again. While the pin holds, the old revision dispatches whatever the queue's owner triggers by hand, with the grants it always had. Otherwise, point the job at the tag URL, keeping its account and audience:
      ```sh
      gcloud scheduler jobs update http <name>-wq-<region> --project=<project> --location=<region> --uri=<tag URL>
      ```
      The pinned revision keeps dispatching on the queue's change notifications and manual calls, so the two take keys from the same queue. If the queue is quiet, queue a key the reconciler handles without side effects, the way the caller normally queues work.
   3. Check the new revision's log every minute or two, for up to 15 minutes, and stop at the first exit 3. While the cron calls the tag URL, keys whose time has come are dispatched only by the new revision, and each denied callback uses up one of the key's attempts, so a key at its last retry goes to the dead-letter queue. Re-enqueue any key the probe dead-lettered once the queue is back on the serving revision:
      ```sh
      (
        set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
        gcloud scheduler jobs describe <name>-wq-<region> --project=<project> --location=<region> \
          --format=json >"$exports/job.json" &&
        gcloud logging read --project=<project> --freshness=30m --format=json \
          'resource.type="cloud_run_revision" AND resource.labels.service_name="<name>-wq-dsp" AND resource.labels.revision_name="<new revision>"' |
          python3 <checker dir>/check_dispatcher_cutover.py probe --revision=<new revision> --tag-url=<tag URL> --job="$exports/job.json"
      )
      ```
      Only this attempt counts. It starts when the cron job was pointed at the tag URL, the job's `userUpdateTime`, and the probe exits 3 unless the job is still `ENABLED` on that URL. A success the revision logged in an earlier attempt, before an interruption and perhaps before its account lost access, proves nothing now, and neither does an earlier failure. It counts the dispatcher's per-pass `Finished N claimed keys: M callbacks succeeded` line, but only when the request log under the same trace shows that request began at or after that time (its timestamp less its latency): a pass an earlier attempt's request began can log its summary after the job moved. A summary whose request log the read doesn't hold yet counts on a later probe. A callback counts when the reconciler took the key: it returned success, a requeue request or keys to queue. `Launched N new keys` proves nothing, because it counts a slot whose claim the pinned revision won. A claim lost to another dispatcher is not among the claimed keys, so a summary with fewer callbacks succeeded than keys claimed is a failed callback, even before its `Failed callback` warning reaches the read. The probe passes (exit 0) only when at least one callback succeeded, no summary reports fewer successes than claims, nothing was logged at warning or above, including `Failed callback`, and no request was answered with 400 or more. Exit 1 means no callback has succeeded yet: queue work and check again, and give up after 15 minutes as for exit 3. Exit 3 means something failed: point the cron job back at the URL the preflight printed, then remove the tag, and leave traffic on the serving revision, which still has its grants:
      ```sh
      gcloud scheduler jobs update http <name>-wq-<region> --project=<project> --location=<region> --uri=<URL the preflight printed> &&
        gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> --remove-tags=handoff
      ```
      The tag is removed only once the job is back on that URL. If the restore fails, run the block again before anything else: a job left calling a removed tag URL stops dispatching keys whose time has come. Then find out why. If the log shows the cron's own requests refused (401 or 403), Cloud Run did not accept the dispatcher's URL as the audience on the tag URL: restore the job as above and stop.
   4. Once it passes, point the cron job back at the URL the preflight printed and pin traffic to that exact revision:
      ```sh
      gcloud scheduler jobs update http <name>-wq-<region> --project=<project> --location=<region> --uri=<URL the preflight printed> &&
        gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> \
          --to-revisions=<new revision>=100 --remove-tags=handoff
      ```
      The traffic moves and the tag goes only once the job is back on that URL; if the restore fails, run the block again. The pin now holds the probed revision, so an apply that makes a later revision gives it no traffic. Drop the pin only by a write that Cloud Run refuses if the service changed after you read it. `gcloud run services update-traffic --to-latest` is not one: an apply between your read and that command would send every request to a revision nobody probed. Neither is `gcloud run services replace`, which puts the service's current `resourceVersion` in the request. Read the service from Cloud Run's v1 API and PUT it back with the read's `resourceVersion`:
      ```sh
      (
        set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
        URL=https://<region>-run.googleapis.com/apis/serving.knative.dev/v1/namespaces/<project>/services/<name>-wq-dsp &&
        curl -sS --fail-with-body -H "Authorization: Bearer $(gcloud auth print-access-token)" "$URL" |
          python3 <checker dir>/check_dispatcher_cutover.py unpin --revision=<new revision> >"$exports/unpin.json" &&
        curl -sS --fail-with-body -X PUT -H "Authorization: Bearer $(gcloud auth print-access-token)" \
          -H 'Content-Type: application/json' --data-binary @"$exports/unpin.json" "$URL"
      )
      ```
      The PUT runs only when the read and `unpin` both succeeded. `unpin` exits 0 and prints the service with all traffic on its latest revision only when the read shows all traffic pinned to `<new revision>`, and `<new revision>` as both the latest created and the latest ready revision of the generation its status reports. A revision created before the read but ready only after the PUT would otherwise take the traffic without changing the service. Exit 3 means a later revision exists or the status lags the spec: keep the pin, and probe the later revision the same way first. The PUT carries the read's `resourceVersion`, so Cloud Run refuses it (HTTP 409) when anything, such as an apply's new revision, changed the service after the read. Keep the pin then too, and start this step again from a fresh read.
7. **Remove the leftover grants.** Until now, every grant the old revision used has stayed live: step 4 forgot its entries rather than deleting them, and the old revision kept its traffic until step 6's probe passed. Wait an hour after step 6 moved all traffic in the last region, the dispatcher's request timeout, so requests the old revision accepted have finished. Leave every grant step 3 marked "keep the live grant": another address still owns each of them, such as the reconciler's observability members or another queue's `run.invoker` on a shared error broker.

   Each one it marked as a candidate is the same binding for every user of `var.service_account`. A service uses the account through every revision that receives traffic or that a tag reaches, not only through its latest template. Another workspace mid-handoff, for example, has a dedicated template while its traffic stays pinned to a revision on the shared account, as step 2 directs. So check what runs as the account in each project and region where it could use the grant:
   ```sh
   (
     set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
     gcloud run services list --project=<project> --region=<region> --format=json >"$exports/services.json" &&
     gcloud run revisions list --project=<project> --region=<region> --format=json >"$exports/revisions.json" &&
     gcloud run jobs list --project=<project> --region=<region> --format=json >"$exports/jobs.json" &&
     gcloud run jobs executions list --project=<project> --region=<region> --format=json >"$exports/executions.json" &&
     python3 <checker dir>/check_dispatcher_cutover.py cleanup --account=<var.service_account> \
       --keep-service=<queue project number>/<queue region>/<name>-rec \
       "$exports/services.json" "$exports/revisions.json" "$exports/jobs.json" "$exports/executions.json"
   )
   ```
   It lists, and keeps the grant for (exit 1):
   - each revision on the account that receives traffic or that a tag reaches;
   - a revision, job or execution that names no account counts as on the account: Cloud Run runs it as the project's default account, which may be this one;
   - one that is active, stopped serving less than an hour ago, or reports no Active condition;
   - each job whose template runs as the account;
   - each unfinished job execution that runs as the account, or whose task identity the listing doesn't show: an execution keeps the task template it started with after its job's template changes;
   - traffic to a revision missing from the listing.

   It ignores only `--keep-service`, this queue's reconciler service and its revisions; a job of the same name still counts. Each `--keep-service` names the reconciler in one place: the project number of the queue's project (`gcloud projects describe <queue project> --format='value(projectNumber)'`), one of `var.regions`, and `<name>-rec`. Pass one for each region the queue runs in, the same set wherever you run the check. A service of the same name in another region or project, such as another queue's `<name>-rec`, still counts, and so does one whose listing doesn't show its project number (`metadata.namespace`) or region (the `cloud.googleapis.com/location` label). Remove a candidate by hand only when the check exits 0 in every such project and region, and the reconciler doesn't use that grant. When you can't list every place the account runs, keep the grant.

No deployed queue has been handed off yet, and every test of the check runs on mocked or hand-built plans; a real provider has differed from the mocks before (the `b/<name>` bucket prefix). So the first caller to hand over a deployed queue first runs step 3 before step 1, as a plan only, and keeps the output. The check must exit 4 with its "create it first" message. After step 1, step 3 must list exactly the entries step 3 names. If either differs, stop before step 4 and report the plan's output on the module: the check may be misreading how the provider plans these entries. Step 6's probe is likewise tested only on hand-built log entries: if it keeps exiting 1 while the new revision's log shows `Finished` lines with succeeded callbacks, report the log entries rather than promoting without it. The unpin rests on replaceService's documented optimistic concurrency ("May provide metadata.resourceVersion to enforce update from last read"), which no deployed handoff has exercised yet: after the first PUT, check that the service's traffic resolves to `<new revision>` with the same selection as step 2 (`gcloud run services describe ... --format=json | python3 <checker dir>/check_dispatcher_cutover.py serving` must exit 0 and print `<new revision>`), and if not, pin it again with `--to-revisions=<new revision>=100` and report it.

`tests/dedicated_dispatcher.tftest.hcl` applies the default on mocks and plans the opt-in over that state. `tests/check_dedicated_dispatcher.py` requires the entries the check reports there to be exactly the ones listed in step 3. It also plans step 5's second plan. `terraform test` can't run `terraform state rm`, so the suite applies the default with the step 3 entries left out, in a state of its own. The checker requires that state to hold exactly the default's entries minus those, as step 4 leaves it. After step 1's account, the suite plans the opt-in over it. The checker requires that plan to pass the check's opt-in test and to revoke no grant of `var.service_account`. Each of the reconciler's telemetry memberships must keep its project, role and member at its address, with no delete or replacement. `test_the_opt_in_with_nothing_revoked_passes` and the retry tests in `tests/check_dispatcher_handoff_test.py` cover the passing path on hand-built plans as well. `tests/check_dispatcher_cutover_test.py` covers steps 2, 6 and 7 on hand-built gcloud output. For `serving` it covers a zero-percent tag listed before the revision serving 100%, split traffic with and without the operator's choice, and the read after the unpin. Its preflight refuses a paused cron job or one in any state but `ENABLED`, and a cron job left on a URL other than its audience. `pausing_the_queue_pauses_the_probe` in `tests/dedicated_dispatcher.tftest.hcl` checks that `paused = true` pauses the cron job that carries the probe. For the probe it covers a denied callback that still answered 200, a refused request, a launched key whose claim was lost, a revision with no succeeded callback, a summary with fewer callbacks succeeded than keys claimed whose warning is not in the read, a success or failure from an earlier attempt, a success logged after the boundary by a request that began before it, and a cron job no longer enabled on the tag URL. For the unpin it covers a later revision, created or ready, a status behind the spec, traffic not pinned to the probed revision, and a read with no `resourceVersion`. The dispatcher package's `TestHandleAsync_LogsSucceededCallbacks` pins the summary line it counts. For the cleanup it covers a service whose latest template is dedicated while a pinned revision still runs as the shared account, a tag, a revision still draining, an unfinished execution on the shared account behind a job template that no longer is, and a revision, job or execution that names no account.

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
| <a name="input_dedicated_dispatcher_service_account"></a> [dedicated\_dispatcher\_service\_account](#input\_dedicated\_dispatcher\_service\_account) | Whether the short-mode dispatcher runs as a service account of its own, created by this module, instead of var.service\_account. Turn it on when var.service\_account holds grants the dispatcher must not carry, such as a signing key. The module then grants the dispatcher's account objectUser on the queue bucket, run.invoker on the reconciler, run.invoker on var.error\_event\_ingress when that is set, and the observability roles whatever var.enable\_observability\_iam says; var.service\_account loses the queue-bucket grant this module gave it. Long mode runs the dispatcher inside the reconciler job, and sharded queues already give each shard's dispatcher its own account, so neither takes it. On a queue that already exists, follow the README's "Moving an existing queue's dispatcher to its own account" before applying it: the opt-in apply would otherwise revoke grants var.service\_account still needs. Turning it off again moves the dispatcher back onto var.service\_account and every grant it holds, so a caller that turned it on to keep the dispatcher off a signing key must not turn it off. | `bool` | `false` | no |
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
| <a name="input_network_tags"></a> [network\_tags](#input\_network\_tags) | Optional network tags on the direct VPC egress of the reconciler service and<br/>the dispatcher service in short mode, and the reconciler job in long mode. The<br/>dispatcher keeps them when dedicated\_dispatcher\_service\_account gives it its<br/>own account. Egress VPC firewall rules can target the reconciler by these tags.<br/>The receiver runs as its own account and stays untagged. Null leaves every<br/>service untagged.<br/><br/>Refused at plan when shards > 1 or regional-connector names any region: the<br/>sharded workqueue's dispatchers do not take tags, and a connector region<br/>egresses through the connector's VMs, which do not carry them. A partly<br/>tagged reconciler would leave that traffic outside a firewall rule on the tags<br/>while the rule looked applied. Refusing fails closed. | `list(string)` | `null` | no |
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
| <a name="output_dedicated_dispatcher"></a> [dedicated\_dispatcher](#output\_dedicated\_dispatcher) | Whether every dispatcher runs as an account other than var.service\_account: the module's own with var.dedicated\_dispatcher\_service\_account, or, when sharded, each shard's own. False in long mode, where the reconciler job runs the dispatcher, and in short mode without the opt-in. Known at plan, unlike an account's email on a first apply, so a caller can refuse a plan that runs a dispatcher as var.service\_account. |
| <a name="output_dispatch_batch_size"></a> [dispatch\_batch\_size](#output\_dispatch\_batch\_size) | Resolved per-pass batch size and, in long mode, per-execution concurrency limit. |
| <a name="output_dispatch_paused"></a> [dispatch\_paused](#output\_dispatch\_paused) | Configured pause state for automatic workqueue dispatch. Already-running reconciles and manual invocations can finish. |
| <a name="output_dispatcher_service_account"></a> [dispatcher\_service\_account](#output\_dispatcher\_service\_account) | The email the dispatcher runs as: the module's own dispatcher account with var.dedicated\_dispatcher\_service\_account, else var.service\_account. Null when sharded, since each shard's dispatcher then runs as an account of its own and no single email names them. A caller that keeps the dispatcher off var.service\_account's grants can refuse to apply when this equals var.service\_account. |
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
