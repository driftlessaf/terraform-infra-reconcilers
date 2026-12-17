#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Tests check_dispatcher_cutover.py on hand-built gcloud output.

ci/tf-module-test.sh runs this from the module with the handoff guard's tests.
The entries follow what the dispatcher logs through clog's GCP handler (its
summary line is pinned by the dispatcher package's
TestHandleAsync_LogsSucceededCallbacks), and
what `gcloud run ... list --format=json` returns.
"""

import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import check_dispatcher_cutover as cutover  # noqa: E402

NEW = "q-wq-dsp-00002-new"
OLD = "q-wq-dsp-00001-old"
SHARED = "shared@p.iam.gserviceaccount.com"
DEDICATED = "q-dsp@p.iam.gserviceaccount.com"
NOW = datetime.datetime(2026, 12, 17, 12, 0, tzinfo=datetime.timezone.utc)


TAG = "https://handoff---q-wq-dsp"
# When the cron job was pointed at TAG: the start of the probe attempt.
ROUTED = "2026-12-17T11:45:00Z"


# The dispatcher logs under its request's trace, and Cloud Run's request log
# carries the same trace.
TRACE = "projects/p/traces/t1"


def entry(message=None, severity="INFO", status=None, revision=NEW, at="2026-12-17T11:50:00Z", trace=TRACE,
          latency="0.5s"):
    e = {"timestamp": at, "severity": severity, "trace": trace,
         "resource": {"type": "cloud_run_revision", "labels": {"revision_name": revision}}}
    if message is not None:
        e["jsonPayload"] = {"message": message}
    if status is not None:
        e["httpRequest"] = {"status": status, "latency": latency}
    return e


def request(**kw):
    """The request log of the pass that logged a summary under the same trace."""
    return entry(status=200, **kw)


def run(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cutover.main(argv, io.StringIO(stdin), now=NOW)
    return status, out.getvalue() + err.getvalue()


def probe(*entries, job=None):
    if job is None:
        job = routed()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "job.json")
        with open(path, "w") as f:
            json.dump(job, f)
        return run(["probe", f"--revision={NEW}", f"--tag-url={TAG}", f"--job={path}"], json.dumps(list(entries)))


def routed(state="ENABLED", uri=TAG, at=ROUTED):
    """The queue's cron job as the probe reads it: pointed at uri at time at."""
    job = cron(state, uri=uri)
    if at is not None:
        job["userUpdateTime"] = at
    return job


def cron(state, uri="https://q-wq-dsp", audience="https://q-wq-dsp"):
    job = {"name": "projects/p/locations/us-central1/jobs/q-wq-us-central1", "state": state,
           "httpTarget": {"uri": uri, "oidcToken": {"serviceAccountEmail": "q-cron@p.iam.gserviceaccount.com",
                                                    "audience": audience}}}
    if audience is None:
        del job["httpTarget"]["oidcToken"]
    return job


class Restored(unittest.TestCase):
    def test_a_cron_on_the_dispatcher_url_is_restored_in_any_state(self):
        for state in ("ENABLED", "PAUSED", "DISABLED"):
            self.assertEqual(run(["restored"], json.dumps(cron(state)))[0], 0, state)

    def test_a_cron_on_a_tag_url_is_not_restored(self):
        for state in ("ENABLED", "PAUSED"):
            status, out = run(["restored"], json.dumps(cron(state, uri="https://handoff---q-wq-dsp")))
            self.assertEqual(status, 3, out)
            self.assertIn("Keep the tag", out)

    def test_unreadable_input_is_refused(self):
        self.assertEqual(run(["restored"], "[]")[0], 2)
        self.assertEqual(run(["restored"], json.dumps(cron("PAUSED", audience=None)))[0], 2)
        self.assertEqual(run(["restored", "--revision=x"], json.dumps(cron("PAUSED")))[0], 2)


class Preflight(unittest.TestCase):
    def test_an_enabled_cron_on_the_dispatcher_url_passes_and_names_it(self):
        status, out = run(["preflight"], json.dumps(cron("ENABLED")))
        self.assertEqual(status, 0, out)
        self.assertEqual(out.strip(), "https://q-wq-dsp")

    def test_a_paused_queue_refuses_the_probe(self):
        status, out = run(["preflight"], json.dumps(cron("PAUSED")))
        self.assertEqual(status, 3, out)
        self.assertIn("don't probe", out)

    def test_any_other_state_refuses_the_probe(self):
        for state in ("DISABLED", "UPDATE_FAILED", None):
            job = cron(state)
            if state is None:
                del job["state"]
            self.assertEqual(run(["preflight"], json.dumps(job))[0], 3, state)

    def test_a_cron_left_on_a_tag_url_refuses_the_probe(self):
        # The probe points the cron at the tag URL; a second preflight must
        # not take that URL for the one to restore.
        status, out = run(["preflight"], json.dumps(cron("ENABLED", uri="https://handoff---q-wq-dsp")))
        self.assertEqual(status, 3, out)
        self.assertIn("--uri=https://q-wq-dsp", out)

    def test_a_paused_cron_left_on_a_tag_url_is_restored_first(self):
        # Resumed, it would call the tag URL again: the preflight names the
        # URL to restore, not the pause that would send the operator on to
        # remove the tag.
        for state in ("PAUSED", "DISABLED", None):
            job = cron(state, uri="https://handoff---q-wq-dsp")
            if state is None:
                del job["state"]
            status, out = run(["preflight"], json.dumps(job))
            self.assertEqual(status, 3, out)
            self.assertIn("--uri=https://q-wq-dsp", out)
            self.assertIn("Keep the tag", out)
            self.assertNotIn("don't probe", out)

    def test_unreadable_input_is_refused(self):
        self.assertEqual(run(["preflight"], "[]")[0], 2)
        self.assertEqual(run(["preflight"], json.dumps(cron("ENABLED", audience=None)))[0], 2)
        self.assertEqual(run(["preflight"], json.dumps(cron("ENABLED", uri=None)))[0], 2)
        self.assertEqual(run(["preflight", "--revision=x"], json.dumps(cron("ENABLED")))[0], 2)


class Probe(unittest.TestCase):
    def test_launched_keys_with_no_failure_pass(self):
        status, out = probe(entry("Launched 2 new keys (wip: 0, batch: 10)"),
                            entry("Finished 2 claimed keys: 2 callbacks succeeded"), request())
        self.assertEqual(status, 0, out)

    def test_a_denied_callback_fails_though_the_request_answered_200(self):
        status, out = probe(
            entry("Finished 1 claimed keys: 0 callbacks succeeded"),
            entry('Failed callback for key "k": rpc error: code = PermissionDenied desc = '
                  'The request was not authorized to invoke this service.', severity="WARNING"),
            entry(status=200))
        self.assertEqual(status, 3, out)
        self.assertIn("Failed callback", out)

    def test_an_unauthenticated_callback_logged_below_warning_still_fails(self):
        status, out = probe(entry("Finished 2 claimed keys: 1 callbacks succeeded"),
                            entry('Failed callback for key "k": rpc error: code = Unauthenticated', severity="INFO"))
        self.assertEqual(status, 3, out)

    def test_an_error_or_a_refused_request_fails(self):
        succeeded = entry("Finished 1 claimed keys: 1 callbacks succeeded")
        for bad in (entry("boom", severity="ERROR"), entry(status=403)):
            self.assertEqual(probe(succeeded, bad)[0], 3, bad)

    def test_no_succeeded_callback_is_inconclusive(self):
        status, out = probe(entry("Launched 0 new keys (wip: 0, batch: 10)"), entry(status=200))
        self.assertEqual(status, 1, out)
        self.assertEqual(probe()[0], 1)

    def test_a_launched_key_whose_claim_was_lost_proves_nothing(self):
        # A lost claim is not a claimed key, and a pass that claims none logs
        # no summary.
        status, out = probe(entry("Launched 1 new keys (wip: 0, batch: 10)"), entry(status=200))
        self.assertEqual(status, 1, out)

    def test_a_summary_with_fewer_successes_than_claims_fails_before_its_warning_is_read(self):
        # The pass answered 200 and its "Failed callback" warning has not
        # reached the read: the summary alone shows a callback failed.
        for summary in ("Finished 2 claimed keys: 1 callbacks succeeded",
                        "Finished 1 claimed keys: 0 callbacks succeeded"):
            status, out = probe(entry(summary), request())
            self.assertEqual(status, 3, (summary, out))
            self.assertIn("claimed keys' callbacks did not succeed", out)

    def test_a_shortfall_counts_though_its_request_began_before_the_attempt(self):
        late = entry("Finished 2 claimed keys: 1 callbacks succeeded", trace="projects/p/traces/t9")
        status, out = probe(late, request(trace="projects/p/traces/t9", latency="600s"),
                            entry("Finished 1 claimed keys: 1 callbacks succeeded"), request())
        self.assertEqual(status, 3, out)

    def test_a_summary_with_more_successes_than_claims_is_unreadable(self):
        self.assertEqual(probe(entry("Finished 1 claimed keys: 2 callbacks succeeded"), request())[0], 2)

    def test_another_revisions_entry_is_refused(self):
        self.assertEqual(probe(entry("Finished 1 claimed keys: 1 callbacks succeeded", revision=OLD))[0], 2)

    def test_a_success_from_an_earlier_attempt_is_no_evidence(self):
        # The revision called back once, the handoff was interrupted and the
        # job restored, its account then lost access, and the job was pointed
        # at the tag again: the earlier success must not promote it.
        earlier = entry("Finished 1 claimed keys: 1 callbacks succeeded", at="2026-12-17T11:40:00Z")
        status, out = probe(earlier, entry("Launched 0 new keys (wip: 0, batch: 10)"), entry(status=200))
        self.assertEqual(status, 1, out)
        self.assertIn("1 earlier entries are from another attempt", out)
        self.assertEqual(probe(earlier)[0], 1)

    def test_a_success_in_this_attempt_passes_after_an_earlier_one(self):
        earlier = entry("Finished 1 claimed keys: 1 callbacks succeeded", at="2026-12-17T11:40:00Z",
                        trace="projects/p/traces/t0")
        status, out = probe(earlier, entry("Finished 1 claimed keys: 1 callbacks succeeded"), request())
        self.assertEqual(status, 0, out)
        self.assertIn("1 callback(s)", out)
        self.assertEqual(probe(entry("Finished 1 claimed keys: 1 callbacks succeeded", at=ROUTED),
                               request(at=ROUTED, latency="0s"))[0], 0)

    def test_a_failure_from_an_earlier_attempt_does_not_count(self):
        earlier = entry('Failed callback for key "k": rpc error: code = PermissionDenied', severity="WARNING",
                        at="2026-12-17T11:40:00Z")
        self.assertEqual(probe(earlier, entry("Finished 1 claimed keys: 1 callbacks succeeded"), request())[0], 0)

    def test_a_request_begun_before_the_attempt_is_no_evidence(self):
        # The job was pointed at the tag at 11:45; a pass a request of an
        # earlier attempt began at 11:40 logs its summary at 11:50.
        late = entry("Finished 1 claimed keys: 1 callbacks succeeded", trace="projects/p/traces/t9")
        for begun in (request(trace="projects/p/traces/t9", latency="600s"),
                      request(trace="projects/p/traces/t9", at="2026-12-17T11:40:00Z", latency="0.5s")):
            status, out = probe(late, begun)
            self.assertEqual(status, 1, out)
            self.assertIn("started before then", out)

    def test_a_summary_without_its_request_log_is_not_counted_yet(self):
        status, out = probe(entry("Finished 1 claimed keys: 1 callbacks succeeded"))
        self.assertEqual(status, 1, out)
        status, out = probe(entry("Finished 1 claimed keys: 1 callbacks succeeded", trace=None), request())
        self.assertEqual(status, 1, out)

    def test_a_job_no_longer_on_the_tag_url_gives_no_evidence(self):
        succeeded = entry("Finished 1 claimed keys: 1 callbacks succeeded")
        status, out = probe(succeeded, job=routed(uri="https://q-wq-dsp"))
        self.assertEqual(status, 3, out)
        self.assertIn("not https://handoff---q-wq-dsp", out)
        for state in ("PAUSED", "DISABLED", None):
            self.assertEqual(probe(succeeded, job=routed(state=state))[0], 3, state)

    def test_unreadable_input_is_refused(self):
        self.assertEqual(probe(job=routed(at=None))[0], 2)
        self.assertEqual(probe(job=routed(at="yesterday"))[0], 2)
        self.assertEqual(probe(job=[])[0], 2)
        self.assertEqual(probe(entry("Finished 1 claimed keys: 1 callbacks succeeded", at=None))[0], 2)
        self.assertEqual(probe(request(latency="soon"))[0], 2)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "job.json")
            with open(path, "w") as f:
                json.dump(routed(), f)
            args = [f"--revision={NEW}", f"--tag-url={TAG}", f"--job={path}"]
            self.assertEqual(run(["probe", *args], "not json")[0], 2)
            self.assertEqual(run(["probe", *args], "{}")[0], 2)
            self.assertEqual(run(["probe", *args[:2]], "[]")[0], 2)
            self.assertEqual(run(["probe", *args[1:]], "[]")[0], 2)
            self.assertEqual(run(["probe", args[0], args[1], f"--job={d}/missing.json"], "[]")[0], 2)
        self.assertEqual(run(["probe"], "[]")[0], 2)


def knative(traffic=None, created=NEW, ready=NEW, generation=3, observed=3, version="123456"):
    """The dispatcher service as Cloud Run's v1 API returns it, pinned to NEW."""
    svc = {"apiVersion": "serving.knative.dev/v1", "kind": "Service",
           "metadata": {"name": "q-wq-dsp", "namespace": "p", "generation": generation, "resourceVersion": version},
           "spec": {"template": {"spec": {"serviceAccountName": DEDICATED}},
                    "traffic": traffic if traffic is not None else [{"revisionName": NEW, "percent": 100}]},
           "status": {"observedGeneration": observed, "latestCreatedRevisionName": created,
                      "latestReadyRevisionName": ready}}
    if version is None:
        del svc["metadata"]["resourceVersion"]
    return svc


def described(traffic, ready=OLD, generation=3, observed=3):
    """The dispatcher service as `gcloud run services describe --format=json`
    returns it, with the traffic Cloud Run reports in its status."""
    svc = knative(created=ready, ready=ready, generation=generation, observed=observed)
    svc["status"]["traffic"] = traffic
    return svc


# A canary that failed or was interrupted leaves its tag at zero percent.
CANARY_TAG = {"revisionName": NEW, "tag": "handoff", "url": TAG}


class Serving(unittest.TestCase):
    def serving(self, svc, *argv):
        return run(["serving", *argv], json.dumps(svc))

    def test_a_tag_only_entry_listed_first_is_not_chosen(self):
        for tag in (CANARY_TAG, dict(CANARY_TAG, percent=0)):
            status, out = self.serving(described([tag, {"revisionName": OLD, "percent": 100}]))
            self.assertEqual((status, out.strip()), (0, OLD), tag)

    def test_the_latest_revision_target_resolves_to_the_latest_ready_revision(self):
        status, out = self.serving(described([CANARY_TAG, {"latestRevision": True, "percent": 100}], ready=OLD))
        self.assertEqual((status, out.strip()), (0, OLD))

    def test_split_traffic_needs_the_operator_to_choose(self):
        svc = described([{"revisionName": NEW, "percent": 10}, {"revisionName": OLD, "percent": 90}])
        status, out = self.serving(svc)
        self.assertEqual(status, 3, out)
        self.assertIn("--revision=", out)
        self.assertIn(f"{NEW} at 10%", out)
        self.assertEqual(self.serving(svc, f"--revision={OLD}"), (0, OLD + "\n"))
        status, out = self.serving(described([CANARY_TAG, {"revisionName": OLD, "percent": 100}]), f"--revision={NEW}")
        self.assertEqual(status, 3, out)

    def test_the_check_after_the_unpin_reads_the_same_way(self):
        # After the unpin all traffic follows the latest revision, which must
        # be the probed one; a leftover tag elsewhere doesn't change that.
        svc = described([{"revisionName": OLD, "tag": "old"}, {"latestRevision": True, "revisionName": NEW,
                                                               "percent": 100}], ready=NEW)
        self.assertEqual(self.serving(svc), (0, NEW + "\n"))

    def test_nothing_serving_or_a_lagging_status_is_refused(self):
        self.assertEqual(self.serving(described([CANARY_TAG]))[0], 3)
        self.assertEqual(self.serving(described([{"revisionName": OLD, "percent": 100}], observed=2))[0], 3)

    def test_input_it_cant_read_exits_2(self):
        self.assertEqual(self.serving([])[0], 2)
        self.assertEqual(self.serving(knative())[0], 2)  # no status.traffic
        self.assertEqual(self.serving(described([{"latestRevision": True, "percent": 100}], ready=None))[0], 2)
        self.assertEqual(self.serving(described([{"revisionName": OLD, "percent": 100}]), "--revision=")[0], 2)
        self.assertEqual(self.serving(described([{"revisionName": OLD, "percent": 100}]), "--job=x")[0], 2)


class Unpin(unittest.TestCase):
    def unpin(self, svc):
        return run(["unpin", f"--revision={NEW}"], json.dumps(svc))

    def test_the_probed_revision_pinned_and_latest_is_unpinned_from_this_read(self):
        status, out = self.unpin(knative(traffic=[{"revisionName": NEW, "percent": 100},
                                                  {"revisionName": OLD, "percent": 0, "tag": "rollback"}]))
        self.assertEqual(status, 0, out)
        got = json.loads(out)
        self.assertEqual(got["metadata"]["resourceVersion"], "123456")
        self.assertEqual(got["spec"]["traffic"], [{"latestRevision": True, "percent": 100},
                                                  {"revisionName": OLD, "percent": 0, "tag": "rollback"}])
        self.assertEqual(got["spec"]["template"], knative()["spec"]["template"])
        self.assertNotIn("status", got)

    def test_a_later_revision_keeps_the_pin(self):
        # An apply made a revision after the probe: --to-latest would send
        # every request to it unprobed.
        for svc in (knative(created="q-wq-dsp-00003-later", ready="q-wq-dsp-00003-later"),
                    knative(created="q-wq-dsp-00003-later")):
            status, out = self.unpin(svc)
            self.assertEqual(status, 3, out)
            self.assertIn("a later revision exists", out)

    def test_a_status_behind_the_spec_keeps_the_pin(self):
        status, out = self.unpin(knative(generation=4, observed=3))
        self.assertEqual(status, 3, out)
        self.assertIn("not 4", out)

    def test_traffic_not_pinned_to_the_probed_revision_keeps_the_pin(self):
        for traffic in ([{"revisionName": OLD, "percent": 100}],
                        [{"revisionName": NEW, "percent": 50}, {"revisionName": OLD, "percent": 50}],
                        [{"latestRevision": True, "percent": 100}],
                        [{"revisionName": NEW, "latestRevision": True, "percent": 100}]):
            self.assertEqual(self.unpin(knative(traffic=traffic))[0], 3, traffic)

    def test_unreadable_input_is_refused(self):
        self.assertEqual(self.unpin(knative(version=None))[0], 2)
        self.assertEqual(self.unpin([])[0], 2)
        bad = knative()
        del bad["spec"]["traffic"]
        self.assertEqual(self.unpin(bad)[0], 2)
        self.assertEqual(run(["unpin"], json.dumps(knative()))[0], 2)
        self.assertEqual(run(["unpin", f"--revision={NEW}", "x.json"], json.dumps(knative()))[0], 2)


PROJECT_NUMBER, REGION = "123456789", "us-central1"
KEPT = f"{PROJECT_NUMBER}/{REGION}/q-rec"


def service(name, traffic, latest=None, region=REGION, project=PROJECT_NUMBER):
    return {"metadata": {"name": name, "namespace": project, "labels": {"cloud.googleapis.com/location": region}},
            "status": {"traffic": traffic, "latestReadyRevisionName": latest}}


def revision(name, svc, account, active="False", since="2026-12-17T10:00:00Z", region=REGION, project=PROJECT_NUMBER):
    rev = {"metadata": {"name": name, "namespace": project,
                        "labels": {"serving.knative.dev/service": svc, "cloud.googleapis.com/location": region}},
           "spec": {"serviceAccountName": account}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    if active is not None:
        rev["status"]["conditions"].append({"type": "Active", "status": active, "lastTransitionTime": since})
    return rev


def job(name, account):
    return {"metadata": {"name": name},
            "spec": {"template": {"spec": {"template": {"spec": {"serviceAccountName": account}}}}}}


def execution(name, job_name, account, done=False):
    ex = {"metadata": {"name": name, "labels": {"run.googleapis.com/job": job_name}},
          "spec": {"template": {"spec": {"serviceAccountName": account}}}, "status": {}}
    if done:
        ex["status"]["completionTime"] = "2026-12-17T09:00:00Z"
    return ex


class Cleanup(unittest.TestCase):
    def cleanup(self, services, revisions, jobs=(), executions=(), keep=(KEPT,)):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for name, listing in (("services", services), ("revisions", revisions), ("jobs", list(jobs)),
                                  ("executions", list(executions))):
                paths.append(os.path.join(d, f"{name}.json"))
                with open(paths[-1], "w") as f:
                    json.dump(listing, f)
            return run(["cleanup", f"--account={SHARED}", *[f"--keep-service={k}" for k in keep], *paths])

    def handed_off(self):
        """This queue after the handoff: its dispatcher serves the dedicated
        revision, the old one retired two hours ago, and the reconciler,
        which is kept, runs as the shared account."""
        return ([service("q-wq-dsp", [{"revisionName": NEW, "percent": 100, "latestRevision": True}], NEW),
                 service("q-rec", [{"revisionName": "q-rec-00001", "percent": 100}])],
                [revision(NEW, "q-wq-dsp", DEDICATED, active="True"), revision(OLD, "q-wq-dsp", SHARED),
                 revision("q-rec-00001", "q-rec", SHARED, active="True")])

    def test_only_the_kept_reconciler_on_the_account_passes(self):
        status, out = self.cleanup(*self.handed_off())
        self.assertEqual(status, 0, out)

    def test_a_pinned_revision_on_the_account_behind_a_dedicated_template_keeps_the_grant(self):
        services, revisions = self.handed_off()
        services.append(service("other-wq-dsp", [{"revisionName": "other-00001", "percent": 100}], "other-00002"))
        revisions += [revision("other-00001", "other-wq-dsp", SHARED, active="True"),
                      revision("other-00002", "other-wq-dsp", DEDICATED)]
        status, out = self.cleanup(services, revisions)
        self.assertEqual(status, 1, out)
        self.assertIn("service other-wq-dsp reaches revision other-00001", out)
        self.assertIn("keep the grant", out)

    def test_a_tag_reaching_a_revision_on_the_account_keeps_the_grant(self):
        services, revisions = self.handed_off()
        services[0]["status"]["traffic"].append({"revisionName": OLD, "percent": 0, "tag": "rollback"})
        status, out = self.cleanup(services, revisions)
        self.assertEqual(status, 1, out)
        self.assertIn("by tag 'rollback'", out)

    def test_a_revision_that_stopped_serving_within_the_hour_keeps_the_grant(self):
        services, revisions = self.handed_off()
        revisions[1] = revision(OLD, "q-wq-dsp", SHARED, since="2026-12-17T11:30:00Z")
        status, out = self.cleanup(services, revisions)
        self.assertEqual(status, 1, out)
        self.assertIn("stopped serving less than an hour ago", out)

    def test_a_revision_on_the_account_with_no_active_condition_keeps_the_grant(self):
        services, revisions = self.handed_off()
        revisions[1] = revision(OLD, "q-wq-dsp", SHARED, active=None)
        self.assertEqual(self.cleanup(services, revisions)[0], 1)

    def test_traffic_to_a_revision_missing_from_the_listing_keeps_the_grant(self):
        services, revisions = self.handed_off()
        del revisions[0]
        self.assertEqual(self.cleanup(services, revisions)[0], 1)

    def test_a_job_on_the_account_keeps_the_grant(self):
        status, out = self.cleanup(*self.handed_off(), jobs=[job("other-wq-req", SHARED)])
        self.assertEqual(status, 1, out)
        self.assertEqual(self.cleanup(*self.handed_off(), jobs=[job("other-wq-req", DEDICATED)])[0], 0)

    def test_an_unfinished_execution_on_the_account_behind_a_dedicated_job_keeps_the_grant(self):
        status, out = self.cleanup(*self.handed_off(), jobs=[job("other-wq-req", DEDICATED)],
                                   executions=[execution("other-wq-req-x1", "other-wq-req", SHARED)])
        self.assertEqual(status, 1, out)
        self.assertIn("execution other-wq-req-x1 of job other-wq-req has not finished and runs as", out)

    def test_a_finished_execution_on_the_account_does_not_count(self):
        status, out = self.cleanup(*self.handed_off(), jobs=[job("other-wq-req", DEDICATED)],
                                   executions=[execution("other-wq-req-x1", "other-wq-req", SHARED, done=True)])
        self.assertEqual(status, 0, out)

    def test_an_unfinished_execution_with_no_task_identity_keeps_the_grant(self):
        ex = execution("other-wq-req-x1", "other-wq-req", SHARED)
        del ex["spec"]
        status, out = self.cleanup(*self.handed_off(), executions=[ex])
        self.assertEqual(status, 1, out)
        self.assertIn("shows no task identity", out)

    def test_an_unfinished_execution_naming_no_account_keeps_the_grant(self):
        # Cloud Run runs a task with no account as the project's default,
        # which may be the shared account.
        for named in (None, ""):
            ex = execution("other-wq-req-x1", "other-wq-req", SHARED)
            task = ex["spec"]["template"]["spec"]
            if named is None:
                del task["serviceAccountName"]
            else:
                task["serviceAccountName"] = named
            status, out = self.cleanup(*self.handed_off(), jobs=[job("other-wq-req", DEDICATED)], executions=[ex])
            self.assertEqual(status, 1, (named, out))
            self.assertIn("execution other-wq-req-x1 of job other-wq-req has not finished and names no account", out)

    def test_a_revision_naming_no_account_keeps_the_grant(self):
        services, revisions = self.handed_off()
        services.append(service("other-wq-dsp", [{"revisionName": "other-00001", "percent": 100}], "other-00001"))
        revisions.append(revision("other-00001", "other-wq-dsp", None, active="True"))
        status, out = self.cleanup(services, revisions)
        self.assertEqual(status, 1, out)
        self.assertIn("service other-wq-dsp reaches revision other-00001, which names no account", out)

    def test_a_job_naming_no_account_keeps_the_grant(self):
        j = job("other-wq-req", SHARED)
        del j["spec"]["template"]["spec"]["template"]["spec"]["serviceAccountName"]
        status, out = self.cleanup(*self.handed_off(), jobs=[j])
        self.assertEqual(status, 1, out)
        self.assertIn("job other-wq-req names no account", out)

    def test_a_job_named_like_the_kept_service_still_counts(self):
        status, out = self.cleanup(*self.handed_off(), jobs=[job("q-rec", SHARED)])
        self.assertEqual(status, 1, out)
        self.assertIn("job q-rec runs as", out)

    def test_a_same_named_service_elsewhere_keeps_the_grant(self):
        # Step 7 passes the same --keep-service wherever it runs, so a q-rec
        # in another region or project, or one the listing doesn't place,
        # is another service that may still use the grant.
        for region, project in (("us-east4", PROJECT_NUMBER), (REGION, "987654321"), (None, PROJECT_NUMBER),
                                (REGION, None)):
            services, revisions = self.handed_off()
            services[1] = service("q-rec", [{"revisionName": "q-rec-00001", "percent": 100}],
                                  region=region, project=project)
            revisions[2] = revision("q-rec-00001", "q-rec", SHARED, active="True", region=region, project=project)
            for listing in (services[1], revisions[2]):
                meta = listing["metadata"]
                if project is None:
                    del meta["namespace"]
                if region is None:
                    del meta["labels"]["cloud.googleapis.com/location"]
            status, out = self.cleanup(services, revisions)
            self.assertEqual(status, 1, (region, project, out))
            self.assertIn("service q-rec reaches revision q-rec-00001", out)
            self.assertIn("revision q-rec-00001 of q-rec runs as", out)
        # Keeping the queue's reconciler in each of its regions keeps only those.
        services, revisions = self.handed_off()
        services.append(service("q-rec", [{"revisionName": "q-rec-00002", "percent": 100}], region="us-east4"))
        revisions.append(revision("q-rec-00002", "q-rec", SHARED, active="True", region="us-east4"))
        self.assertEqual(self.cleanup(services, revisions)[0], 1)
        self.assertEqual(self.cleanup(services, revisions, keep=(KEPT, f"{PROJECT_NUMBER}/us-east4/q-rec"))[0], 0)

    def test_a_keep_service_that_does_not_place_the_service_is_refused(self):
        for keep in ("q-rec", f"{REGION}/q-rec", f"proj/{REGION}/q-rec", f"{PROJECT_NUMBER}/{REGION}/", ""):
            self.assertEqual(self.cleanup(*self.handed_off(), keep=(keep,))[0], 2, keep)

    def test_the_reconciler_unkept_counts(self):
        self.assertEqual(self.cleanup(*self.handed_off(), keep=())[0], 1)

    def test_unreadable_listings_are_refused(self):
        services, revisions = self.handed_off()
        del services[0]["status"]["traffic"]
        self.assertEqual(self.cleanup(services, revisions)[0], 2)
        self.assertEqual(self.cleanup({"items": []}, revisions)[0], 2)
        self.assertEqual(run(["cleanup", f"--account={SHARED}"])[0], 2)
        self.assertEqual(self.cleanup(*self.handed_off(), executions=[{"metadata": {}}])[0], 2)


if __name__ == "__main__":
    unittest.main()
