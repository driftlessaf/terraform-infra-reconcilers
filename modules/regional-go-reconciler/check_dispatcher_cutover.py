#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Decide the live steps of a dispatcher handoff (README, "Moving an
existing queue's dispatcher to its own account") from what gcloud reads.

serving: the revision that serves the dispatcher's normal traffic, which
step 2 pins and the check after the unpin expects, from the service as
gcloud describes it:

  gcloud run services describe NAME-wq-dsp --project=PROJECT --region=REGION \\
    --format=json | python3 check_dispatcher_cutover.py serving [--revision=REVISION]

It counts only the traffic targets Cloud Run reports with a positive share,
so a zero-percent tag, such as one an interrupted canary left, is never
chosen however the list orders it. Exits 0 and prints the revision when one
revision serves all of it, or when --revision names one of several that
share it. Exits 3 when the traffic is split and --revision names none of
them (the operator chooses the revision to trust), when nothing has a
positive share, or when the status lags the spec, and 2 on input it can't
read.

preflight: whether the queue's cron job dispatches on its own and calls the
dispatcher's own URL, so the probe may point it at the new revision's tag
URL. A paused queue (var.paused, or a paused cron job) must not have its keys
dispatched, and a job already on another URL, as an interrupted probe leaves
it, would give the wrong URL to restore. It reads the queue's cron job in the
region:

  gcloud scheduler jobs describe NAME-wq-REGION --project=PROJECT --location=REGION \\
    --format=json | python3 check_dispatcher_cutover.py preflight

Exits 0 and prints the job's URL when the job is ENABLED and calls the
dispatcher's own URL (its OIDC audience), 3 when it is in any other state or
left on another URL, and 2 on input it can't read. It checks the URL first,
whatever the job's state: a job paused while it points at the tag URL calls
that URL again when it is resumed, so it must be restored before the tag
goes.

restored: whether the queue's cron job calls the dispatcher's own URL again,
in any state, so the handoff tag may be removed. It reads the job as
preflight does:

  ( set -o pipefail &&
    gcloud scheduler jobs describe NAME-wq-REGION --project=PROJECT --location=REGION \\
      --format=json | python3 check_dispatcher_cutover.py restored ) &&
    gcloud run services update-traffic NAME-wq-dsp --project=PROJECT --region=REGION --remove-tags=handoff

Exits 0 when the job's URL is its OIDC audience, 3 when it calls another URL,
and 2 on input it can't read.

probe: whether the dispatcher revision under test dispatched work and every
callback it made succeeded in this attempt. It reads the queue's cron job as
it is now and that revision's log, which holds only the passes the cron job
makes on the tag URL while normal traffic stays pinned elsewhere:

  (
    set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
    gcloud scheduler jobs describe NAME-wq-REGION --project=PROJECT --location=REGION \\
      --format=json >"$exports/job.json" &&
    gcloud logging read --project=PROJECT --freshness=30m --format=json \\
      'resource.type="cloud_run_revision" AND resource.labels.revision_name="REVISION"' |
      python3 check_dispatcher_cutover.py probe --revision=REVISION --tag-url=TAG_URL --job="$exports/job.json"
  )

The attempt starts when the job was pointed at the tag URL, its
userUpdateTime, and the job must still be ENABLED on that URL. Entries
logged before then belong to an earlier attempt, perhaps before the
revision's account lost access, so they count neither way. A pass logs its
summary when its callbacks return, so a request an earlier attempt sent can
log one after the boundary: a summary counts only when its trace's request
log shows that request started at or after the boundary (its timestamp less
its latency, which is no later than its start whichever end Cloud Run stamps).
The dispatcher logs under the request's trace (gcp.WithCloudTraceContext), so
a summary whose request log is not in the read yet counts once it is.

The dispatcher answers 200 even when a callback fails: it logs the failure as
a warning ("Failed callback for key ...") and requeues the key. Its
"Launched N new keys" line counts slots before their claims, so a key another
dispatcher claimed first still counts there. So the probe counts the
dispatcher's per-pass "Finished N claimed keys: M callbacks succeeded" line,
written once the pass's callbacks return: a callback counts when it returned
success, a requeue request or keys to queue, that is when the reconciler took
the key. A claim lost to another dispatcher is not counted among the claimed
keys, so a summary with fewer callbacks succeeded than keys claimed reports a
failed callback by itself, whether or not its warning is in the read yet. It
passes only when at least one callback succeeded, no summary since the
boundary reports fewer successes than claims, nothing is logged at warning or
above since the boundary, and no request answered 400 or above. Exits 0
when it passes, 1 when no callback of the revision has succeeded yet in this
attempt (queue work and probe again), 3 when anything failed or the job no
longer calls the tag URL, and 2 on input it can't read or that holds another
revision's entries.

unpin: the service to PUT to drop the pin on the probed revision, so later
revisions take traffic again, from the service as Cloud Run's v1 API returns
it:

  (
    set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
    URL=https://REGION-run.googleapis.com/apis/serving.knative.dev/v1/namespaces/PROJECT/services/NAME-wq-dsp &&
    curl -sS --fail-with-body -H "Authorization: Bearer $(gcloud auth print-access-token)" "$URL" |
      python3 check_dispatcher_cutover.py unpin --revision=REVISION >"$exports/unpin.json" &&
    curl -sS --fail-with-body -X PUT -H "Authorization: Bearer $(gcloud auth print-access-token)" \\
      -H 'Content-Type: application/json' --data-binary @"$exports/unpin.json" "$URL"
  )

It prints the service with traffic set to its latest revision, keeping the
read's metadata.resourceVersion, so Cloud Run refuses the PUT if the service
changed after the read (replaceService's optimistic concurrency). gcloud run
services replace puts the current resourceVersion in the request, so it does
not. A matching version alone doesn't settle which revision "latest" is: a
revision created before the read but ready after the PUT would take the
traffic without changing the service. So it exits 0 only when the read shows
all traffic pinned to REVISION, and REVISION as both the latest created and the
latest ready revision of the generation the status reports, 3 otherwise, and
2 on input it can't read.

cleanup: whether anything in a project and region may still use a grant of
the shared account, from four gcloud listings saved as JSON:

  (
    set -o pipefail && exports=$(mktemp -d) && trap 'rm -rf "$exports"' EXIT &&
    gcloud run services list --project=PROJECT --region=REGION --format=json >"$exports/services.json" &&
    gcloud run revisions list --project=PROJECT --region=REGION --format=json >"$exports/revisions.json" &&
    gcloud run jobs list --project=PROJECT --region=REGION --format=json >"$exports/jobs.json" &&
    gcloud run jobs executions list --project=PROJECT --region=REGION --format=json >"$exports/executions.json" &&
    python3 check_dispatcher_cutover.py cleanup --account=SHARED_EMAIL \\
      --keep-service=QUEUE_PROJECT_NUMBER/QUEUE_REGION/NAME-rec ... \\
      "$exports/services.json" "$exports/revisions.json" "$exports/jobs.json" "$exports/executions.json"
  )

Each export, like a saved plan, can hold plaintext environment values, so it
stays in a private directory the trap removes, and nothing runs after a
command that failed.

A service uses the account through every revision that receives traffic or
that a tag reaches, not just its latest template: a service pinned to an old
revision, as the handoff's own step 2 pins one, runs as the old revision's
account. A revision that stopped receiving traffic less than an hour ago, the
dispatcher's request timeout, may still be finishing requests, and one whose
Active condition is missing can't be ruled out. A job may run at any time as
its template's account, and an execution that has not finished keeps the task
template it started with, whatever its job's template says now, so each
unfinished execution counts by its own task identity, and one whose identity
the listing does not show counts too. Each such user is listed and the grant
kept (exit 1); --keep-service excludes services and their revisions only.
Each --keep-service names one service by project number, region and name, as
the listing's metadata.namespace and cloud.googleapis.com/location label
show it: a service of the same name in another region or project, or one
whose listing doesn't show where it runs, still counts. Exits 0 when there
is none, and 2 on input it can't read.
"""

import datetime
import json
import re
import sys

SUMMARY = re.compile(r"^Finished (\d+) claimed keys: (\d+) callbacks succeeded$")
KEEP = re.compile(r"^(\d+)/([a-z0-9-]+)/([a-z0-9-]+)$")
LOCATION = "cloud.googleapis.com/location"


def placed(meta, name):
    """(project number, region, name) of a listed service or revision,
    with None for what the listing doesn't show."""
    return (meta.get("namespace"), (meta.get("labels") or {}).get(LOCATION), name)
FAILED_SEVERITIES = {"WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
DRAIN = datetime.timedelta(hours=1)


class Unreadable(Exception):
    """Input that is not the gcloud output the check reads."""


def message(entry):
    payload = entry.get("jsonPayload")
    if isinstance(payload, dict) and isinstance(payload.get("message"), str):
        return payload["message"]
    return entry.get("textPayload") if isinstance(entry.get("textPayload"), str) else ""


def attempt_start(job, tag_url):
    """(status, start, line): when the probe attempt the cron job is running
    began, or, with a nonzero status, why there is none."""
    if not isinstance(job, dict) or not job.get("name"):
        raise Unreadable("not a Scheduler job")
    if job.get("state") != "ENABLED":
        return 3, None, (f"{job['name']} is {job.get('state') or 'in no state'}: no probe attempt is running. "
                         "Point it back at the URL the preflight printed and start step 6 again.")
    uri = (job.get("httpTarget") or {}).get("uri")
    if uri != tag_url:
        return 3, None, (f"{job['name']} calls {uri}, not {tag_url}: no probe attempt is running on the tag. "
                         "Run the preflight and point the job at the tag URL again.")
    return 0, timestamp(job.get("userUpdateTime")), ""


def duration(value):
    """Seconds in a Cloud Logging duration such as "0.523s"."""
    if not isinstance(value, str) or not value.endswith("s"):
        raise Unreadable(f"{value!r} is not a duration")
    try:
        return datetime.timedelta(seconds=float(value[:-1]))
    except ValueError as e:
        raise Unreadable(f"{value!r} is not a duration") from e


def request_starts(entries):
    """The earliest start each trace's request log shows: its timestamp less
    its latency."""
    starts = {}
    for entry in entries:
        request = entry.get("httpRequest") if isinstance(entry, dict) else None
        trace = entry.get("trace") if isinstance(entry, dict) else None
        if not isinstance(request, dict) or not isinstance(trace, str) or not trace:
            continue
        begun = timestamp(entry.get("timestamp")) - duration(request.get("latency", "0s"))
        starts[trace] = min(begun, starts.get(trace, begun))
    return starts


def probe(entries, revision, job, tag_url):
    """(status, lines) for the probe of revision over its log entries, counting
    only those of the attempt the cron job is running."""
    if not isinstance(entries, list):
        raise Unreadable("the log is not a JSON list of entries")
    status, start, line = attempt_start(job, tag_url)
    if status:
        return status, [line]
    succeeded, failures, earlier, unproven = 0, [], 0, 0
    starts = request_starts(entries)
    for entry in entries:
        if not isinstance(entry, dict):
            raise Unreadable("a log entry is not an object")
        labels = (entry.get("resource") or {}).get("labels") or {}
        if labels.get("revision_name") != revision:
            raise Unreadable(f"an entry is from revision {labels.get('revision_name')!r}, not {revision}")
        if timestamp(entry.get("timestamp")) < start:
            earlier += 1
            continue
        text = message(entry)
        status = (entry.get("httpRequest") or {}).get("status")
        if entry.get("severity") in FAILED_SEVERITIES or "Failed callback" in text:
            failures.append(f"{entry.get('timestamp')} {entry.get('severity')}: {text}")
        elif isinstance(status, int) and status >= 400:
            failures.append(f"{entry.get('timestamp')} HTTP {status}")
        if m := SUMMARY.match(text):
            claimed, ok = int(m.group(1)), int(m.group(2))
            if ok > claimed:
                raise Unreadable(f"a summary reports more callbacks succeeded than keys claimed: {text}")
            if ok < claimed:
                failures.append(f"{entry.get('timestamp')}: {claimed - ok} of {claimed} claimed keys' callbacks "
                                f"did not succeed ({text})")
            begun = starts.get(entry.get("trace"))
            if begun is None or begun < start:
                unproven += 1
                continue
            succeeded += ok
    if failures:
        return 3, [f"{revision} failed: {f}" for f in failures] + [
            f"stop: keep traffic on the serving revision and find out why {revision} failed"]
    since = f"since {start.isoformat()}, when the cron job was pointed at {tag_url}"
    if succeeded == 0:
        skipped = f" ({earlier} earlier entries are from another attempt and don't count)" if earlier else ""
        if unproven:
            skipped += (f" ({unproven} summaries come from requests that started before then, or whose request "
                        "log is not in the read yet, and don't count)")
        return 1, [f"no callback of {revision} has succeeded {since}{skipped}: queue work and probe again"]
    return 0, [f"{succeeded} callback(s) of {revision} succeeded {since}, and none failed"]


def timestamp(value):
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as e:
        raise Unreadable(f"{value!r} is not a time") from e


def users(services, revisions, jobs, executions, account, keep, now):
    """What outside the kept services may still run as account."""
    for listing in (services, revisions, jobs, executions):
        if not isinstance(listing, list) or not all(isinstance(x, dict) for x in listing):
            raise Unreadable("a listing is not a JSON list of objects")
    found = []
    by_name = {}
    for rev in revisions:
        name = (rev.get("metadata") or {}).get("name")
        if not name:
            raise Unreadable("a revision has no name")
        by_name[name] = rev

    def as_whom(spec):
        """How spec's identity relates to account: "runs as", "may run as"
        when it names none (Cloud Run then runs it as the project's default
        account, which may be account), or None."""
        named = (spec or {}).get("serviceAccountName")
        if not named:
            return "names no account, so may run as"
        return "runs as" if named == account else None

    for svc in services:
        name = (svc.get("metadata") or {}).get("name")
        if not name:
            raise Unreadable("a service has no name")
        if placed(svc.get("metadata") or {}, name) in keep:
            continue
        status = svc.get("status") or {}
        traffic = status.get("traffic")
        if not isinstance(traffic, list):
            raise Unreadable(f"service {name} has no traffic list")
        for t in traffic:
            if not (t.get("percent") or t.get("tag")):
                continue
            rev_name = t.get("revisionName") or (status.get("latestReadyRevisionName") if t.get("latestRevision") else None)
            rev = by_name.get(rev_name)
            if rev is None:
                found.append(f"service {name} sends traffic to {rev_name!r}, which is not in the revision listing")
                continue
            if whom := as_whom(rev.get("spec")):
                how = f"tag {t['tag']!r}" if t.get("tag") else f"{t.get('percent')}% of traffic"
                found.append(f"service {name} reaches revision {rev_name}, which {whom} {account}, by {how}")

    for rev_name, rev in sorted(by_name.items()):
        meta = rev.get("metadata") or {}
        service = (meta.get("labels") or {}).get("serving.knative.dev/service")
        whom = as_whom(rev.get("spec"))
        if placed(meta, service) in keep or not whom:
            continue
        active = [c for c in (rev.get("status") or {}).get("conditions") or [] if c.get("type") == "Active"]
        if not active:
            found.append(f"revision {rev_name} of {service} {whom} {account} and reports no Active condition")
        elif active[0].get("status") == "True":
            found.append(f"revision {rev_name} of {service} {whom} {account} and is active")
        elif now - timestamp(active[0].get("lastTransitionTime")) < DRAIN:
            found.append(f"revision {rev_name} of {service} {whom} {account} and stopped serving less than an hour ago")

    for job in jobs:
        name = (job.get("metadata") or {}).get("name")
        spec = ((((job.get("spec") or {}).get("template") or {}).get("spec") or {}).get("template") or {}).get("spec")
        if whom := as_whom(spec):
            found.append(f"job {name} {whom} {account}")

    for ex in executions:
        meta = ex.get("metadata") or {}
        name = meta.get("name")
        if not name:
            raise Unreadable("an execution has no name")
        if (ex.get("status") or {}).get("completionTime"):
            continue
        task = ((ex.get("spec") or {}).get("template") or {}).get("spec")
        job_name = (meta.get("labels") or {}).get("run.googleapis.com/job")
        if not isinstance(task, dict):
            found.append(f"execution {name} of job {job_name} has not finished and the listing shows no task identity")
        elif whom := as_whom(task):
            found.append(f"execution {name} of job {job_name} has not finished and {whom} {account}")
    return sorted(set(found))


def unpin(svc, revision):
    """(status, service or line): the service to PUT to route all traffic to
    its latest revision, or why the read does not show REVISION as that
    revision with all traffic pinned to it."""
    if not isinstance(svc, dict):
        raise Unreadable("not a Cloud Run service")
    meta, spec, status = svc.get("metadata"), svc.get("spec"), svc.get("status")
    if not all(isinstance(x, dict) for x in (meta, spec, status)) or not meta.get("name"):
        raise Unreadable("not a Cloud Run service")
    if not meta.get("resourceVersion"):
        raise Unreadable(f"service {meta['name']} has no metadata.resourceVersion to replace it from")
    traffic = spec.get("traffic")
    if not isinstance(traffic, list) or not all(isinstance(t, dict) for t in traffic):
        raise Unreadable(f"service {meta['name']} has no traffic list")
    problems = []
    if status.get("observedGeneration") != meta.get("generation"):
        problems.append(f"its status is for generation {status.get('observedGeneration')}, not "
                        f"{meta.get('generation')}: read it again once Cloud Run has caught up")
    for key in ("latestCreatedRevisionName", "latestReadyRevisionName"):
        if status.get(key) != revision:
            problems.append(f"its {key} is {status.get(key)!r}: a later revision exists, so probe that one first")
    serving = [t for t in traffic if t.get("percent")]
    if len(serving) != 1 or serving[0].get("revisionName") != revision or serving[0].get("percent") != 100 \
            or serving[0].get("latestRevision"):
        problems.append(f"its traffic is not pinned to {revision} at 100%: {serving}")
    if problems:
        return 3, [f"service {meta['name']}: {p}" for p in problems] + ["keep the pin"]
    out = {k: v for k, v in svc.items() if k != "status"}
    out["spec"] = dict(spec, traffic=[{"latestRevision": True, "percent": 100}] + [
        t for t in traffic if not t.get("percent")])
    return 0, out


def serving(svc, chosen=None):
    """(status, line): the revision serving the service's normal traffic, or
    why the read can't name one. Only targets with a positive share serve
    it: a tag-only target, such as a failed canary's, has none, whatever its
    place in the list. With the traffic split, chosen must name one of the
    revisions serving it."""
    if not isinstance(svc, dict):
        raise Unreadable("not a Cloud Run service")
    meta, status = svc.get("metadata"), svc.get("status")
    if not all(isinstance(x, dict) for x in (meta, status)) or not meta.get("name"):
        raise Unreadable("not a Cloud Run service")
    traffic = status.get("traffic")
    if not isinstance(traffic, list) or not all(isinstance(t, dict) for t in traffic):
        raise Unreadable(f"service {meta['name']} has no status.traffic list")
    if status.get("observedGeneration") != meta.get("generation"):
        return 3, (f"service {meta['name']}: its status is for generation {status.get('observedGeneration')}, not "
                   f"{meta.get('generation')}: read it again once Cloud Run has caught up")
    shares = {}
    for t in traffic:
        percent = t.get("percent")
        if not isinstance(percent, int) or isinstance(percent, bool) or percent <= 0:
            continue
        name = t.get("revisionName") or (status.get("latestReadyRevisionName") if t.get("latestRevision") else None)
        if not name:
            raise Unreadable(f"service {meta['name']} sends {percent}% to a target that names no revision")
        shares[name] = shares.get(name, 0) + percent
    split = ", ".join(f"{name} at {percent}%" for name, percent in sorted(shares.items()))
    if not shares:
        return 3, f"service {meta['name']}: no traffic target has a positive share, so nothing serves it"
    if chosen is not None:
        if chosen in shares:
            return 0, chosen
        return 3, f"service {meta['name']}: {chosen} serves none of its traffic; serving: {split}"
    if len(shares) > 1:
        return 3, (f"service {meta['name']}: its traffic is split ({split}): choose the revision you trust and "
                   "run again with --revision=<that revision>")
    return 0, next(iter(shares))


def job_target(job):
    """The Scheduler job's URI and OIDC audience."""
    if not isinstance(job, dict) or not job.get("name"):
        raise Unreadable("not a Scheduler job")
    target = job.get("httpTarget") or {}
    uri = target.get("uri")
    audience = (target.get("oidcToken") or {}).get("audience")
    if not uri or not audience:
        raise Unreadable(f"{job['name']} has no URI or no OIDC audience")
    return uri, audience


def left_on(job, uri, audience):
    return (f"{job['name']} calls {uri}, not the dispatcher's own URL {audience}: an earlier probe may have "
            f"left it on a tag URL. Keep the tag, point the job back with --uri={audience}, which leaves its "
            "state as it is, and run this check again.")


def preflight(job):
    """(status, line): whether the queue's cron job dispatches on its own and
    calls the dispatcher's own URL, and that URL, which the probe restores,
    or why not. The URL comes first: a paused job left on a tag URL calls it
    again once resumed."""
    uri, audience = job_target(job)
    if uri != audience:
        return 3, left_on(job, uri, audience)
    state = job.get("state")
    if state != "ENABLED":
        return 3, (f"{job['name']} is {state or 'in no state'}: the queue does not dispatch on its own, so don't "
                   "probe, which would dispatch its keys. Keep the pin and the old grants, and resume at step 6 "
                   "once the queue's owner resumes the queue.")
    return 0, uri


def restored(job):
    """(status, line): whether the queue's cron job calls the dispatcher's
    own URL, whatever its state, so the handoff tag may go."""
    uri, audience = job_target(job)
    if uri != audience:
        return 3, left_on(job, uri, audience)
    return 0, f"{job['name']} calls the dispatcher's own URL {uri} ({job.get('state') or 'in no state'})"


def main(argv, stdin, now=None):
    if not argv or argv[0] not in ("serving", "preflight", "restored", "probe", "unpin", "cleanup"):
        print("usage: check_dispatcher_cutover.py serving [--revision=REVISION] < SERVICE.json\n"
              "       check_dispatcher_cutover.py preflight < CRON_JOB.json\n"
              "       check_dispatcher_cutover.py restored < CRON_JOB.json\n"
              "       check_dispatcher_cutover.py probe --revision=REVISION --tag-url=URL --job=JOB.json < LOG.json\n"
              "       check_dispatcher_cutover.py unpin --revision=REVISION < SERVICE.json > UNPIN.json\n"
              "       check_dispatcher_cutover.py cleanup --account=EMAIL [--keep-service=PROJECT_NUMBER/REGION/NAME ...] "
              "SERVICES.json REVISIONS.json JOBS.json EXECUTIONS.json", file=sys.stderr)
        return 2
    mode, opts, files = argv[0], {}, []
    keep = set()
    for arg in argv[1:]:
        if arg.startswith("--keep-service="):
            if not (m := KEEP.match(arg.split("=", 1)[1])):
                print("--keep-service takes PROJECT_NUMBER/REGION/NAME, such as 123456789/us-central1/q-rec",
                      file=sys.stderr)
                return 2
            keep.add(m.groups())
        elif arg.startswith("--") and "=" in arg:
            key, value = arg[2:].split("=", 1)
            opts[key] = value
        else:
            files.append(arg)
    try:
        if mode == "serving":
            if files or keep or set(opts) - {"revision"} or ("revision" in opts and not opts["revision"]):
                print("serving takes the service on stdin and at most --revision=REVISION", file=sys.stderr)
                return 2
            status, line = serving(json.load(stdin), opts.get("revision"))
            print(line, file=sys.stderr if status else sys.stdout)
            return status
        if mode in ("preflight", "restored"):
            if opts or files or keep:
                print(f"{mode} takes the cron job on stdin", file=sys.stderr)
                return 2
            status, line = (preflight if mode == "preflight" else restored)(json.load(stdin))
            print(line, file=sys.stderr if status else sys.stdout)
            return status
        if mode == "probe":
            if files or keep or set(opts) != {"revision", "tag-url", "job"} or not all(opts.values()):
                print("probe takes --revision=REVISION, --tag-url=URL, --job=JOB.json and the log on stdin",
                      file=sys.stderr)
                return 2
            with open(opts["job"]) as f:
                job = json.load(f)
            status, lines = probe(json.load(stdin), opts["revision"], job, opts["tag-url"])
            for line in lines:
                print(line, file=sys.stderr if status else sys.stdout)
            return status
        if mode == "unpin":
            if files or keep or set(opts) != {"revision"} or not opts["revision"]:
                print("unpin takes --revision=REVISION and the service on stdin", file=sys.stderr)
                return 2
            status, result = unpin(json.load(stdin), opts["revision"])
            if status:
                for line in result:
                    print(line, file=sys.stderr)
            else:
                json.dump(result, sys.stdout)
                print()
            return status
        if not opts.get("account") or set(opts) != {"account"} or len(files) != 4:
            print("cleanup takes --account=EMAIL, any --keep-service=PROJECT_NUMBER/REGION/NAME, and four listings",
                  file=sys.stderr)
            return 2
        listings = []
        for path in files:
            with open(path) as f:
                listings.append(json.load(f))
        found = users(*listings, opts["account"], keep, now or datetime.datetime.now(datetime.timezone.utc))
    except (Unreadable, ValueError, OSError) as e:
        print(f"can't read the input: {e}", file=sys.stderr)
        return 2
    for line in found:
        print(line, file=sys.stderr)
    if found:
        print(f"keep the grant: something here may still run as {opts['account']}", file=sys.stderr)
        return 1
    kept = ", ".join("/".join(k) for k in sorted(keep))
    print(f"nothing outside {kept or 'the listings'} runs as {opts['account']} here")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin))
