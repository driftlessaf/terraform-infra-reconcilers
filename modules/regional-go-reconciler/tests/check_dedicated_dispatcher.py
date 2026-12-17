#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Check the identities tests/dedicated_dispatcher.tftest.hcl's plans render.

Reads `terraform test -json -verbose` on stdin. ci/tf-module-test.sh passes
the instance's test filter as --filter=FILE (empty for the whole suite). With
no filter, or this file's, every expected run must have planned: input with
no plan for one, including empty input or a renamed fixture, fails. With
another file's filter the plans are not this file's and nothing is checked,
but the fixture must still exist, so renaming it can't make every instance
skip. For this file, the Cloud Run services' template accounts and every IAM
member naming either account must match the expected sets exactly: a
dispatcher that runs as the reconciler's account, a grant left on the wrong
account, or a grant at a new address fails.

ACCOUNT_STEP_RUN is the README's step 1 over that same state: a plan
targeting the dispatcher's account, which --create-account must pass, with
the account's ID suffix as its only other create.

HANDOFF_RUN plans the opt-in over state the default applied. The grants of
the shared account that check_dispatcher_handoff.py finds it revoking must be
exactly HANDOFF, the entries the README's handoff tells callers to forget.

The last three runs stand in for the handoff's second plan. DETACHED_RUN's
applied state must hold exactly APPLIED_RUN's managed addresses minus
HANDOFF, which is what terraform state rm of those entries leaves. Over it
plus the dispatcher's account, SECOND_RUN must pass the guard, revoke nothing
of the shared account, and keep every reconciler telemetry membership
APPLIED_RUN holds at its address, with the same project, role and member,
planning neither its deletion nor its replacement.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from check_dispatcher_handoff import (  # noqa: E402
    Unresolved, account_step_problems, analyse, deleted_containers, deleted_targets, grants, opt_in_problems,
    revocations, weakened_identity,
)

TEST_FILE = "tests/dedicated_dispatcher.tftest.hcl"
SHARED = "fixture@fixture-project.iam.gserviceaccount.com"
DEDICATED = "fixture-dispatcher@fixture-project.iam.gserviceaccount.com"

DISPATCHER_SERVICE = 'module.dispatcher-service[0].module.this.google_cloud_run_v2_service.this["us-central1"]'
RECONCILER_SERVICE = 'module.reconciler[0].module.this.google_cloud_run_v2_service.this["us-central1"]'

OBSERVABILITY = {
    "metrics-writer[0]": "roles/monitoring.metricWriter",
    "trace-writer[0]": "roles/cloudtrace.agent",
    "profiler-writer[0]": "roles/cloudprofiler.agent",
}


def observability(prefix):
    return {(f"{prefix}.google_project_iam_member.{name}", role) for name, role in OBSERVABILITY.items()}


# The dispatcher's grants other than observability, by the account it runs as.
DISPATCH = {
    ('google_storage_bucket_iam_member.queue-writers["dispatcher"]', "roles/storage.objectUser"),
    ('module.dispatcher-calls-target["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls', "roles/run.invoker"),
    ('module.dispatcher-calls-error-broker["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls', "roles/run.invoker"),
}
DISPATCHER_OBSERVABILITY = observability("module.dispatcher-service[0].module.this")
RECONCILER_OBSERVABILITY = observability("module.reconciler[0].module.this")

# run name -> (dispatcher account, reconciler account, grants by account)
EXPECTED = {
    # The default. The shared account's dispatcher observability members are
    # the addresses the input's upgrade note tells callers to forget.
    "shared_dispatcher_account": (SHARED, SHARED, {
        SHARED: {
            ('google_storage_bucket_iam_member.queue-writers["extra-0"]', "roles/storage.objectUser"),
            ('module.dispatcher-calls-target["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls', "roles/run.invoker"),
            ('module.dispatcher-calls-error-broker["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls', "roles/run.invoker"),
        } | DISPATCHER_OBSERVABILITY | RECONCILER_OBSERVABILITY,
    }),
    "dedicated_dispatcher_account": (DEDICATED, SHARED, {
        DEDICATED: DISPATCH | DISPATCHER_OBSERVABILITY,
        SHARED: RECONCILER_OBSERVABILITY,
    }),
    "dedicated_dispatcher_account_with_caller_managed_observability": (DEDICATED, SHARED, {
        DEDICATED: DISPATCH | DISPATCHER_OBSERVABILITY,
        SHARED: set(),
    }),
}


HANDOFF_RUN = "opt_in_over_existing_shared_state"
HANDOFF = sorted([
    'google_storage_bucket_iam_member.queue-writers["extra-0"]',
    'module.dispatcher-calls-error-broker["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls',
    'module.dispatcher-calls-target["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls',
] + [address for address, _ in DISPATCHER_OBSERVABILITY])
APPLIED_RUN = "existing_shared_state"
DETACHED_RUN = "existing_shared_state_after_the_handoff"
SECOND_RUN = "opt_in_after_the_handoff"
ACCOUNT_STEP_RUN = "step_1_over_existing_shared_state"
REQUIRED = set(EXPECTED) | {HANDOFF_RUN, SECOND_RUN, ACCOUNT_STEP_RUN}
REQUIRED_STATES = {APPLIED_RUN, DETACHED_RUN}


def managed(module):
    """Managed resources in a test_state module, by address."""
    found = {r["address"]: r.get("values") or {} for r in module.get("resources", []) if r.get("mode") == "managed"}
    for child in module.get("child_modules", []):
        found |= managed(child)
    return found


def check_detached(applied, detached):
    want = set(applied) - set(HANDOFF)
    got = set(detached)
    return ([f"the detached state lacks {a}, which the handoff doesn't forget" for a in sorted(want - got)]
            + [f"the detached state holds {a}, which the handoff forgets or the default never applied" for a in sorted(got - want)])


def refused(plan, detached=frozenset()):
    """What makes the guard exit 3 on a plan besides a revocation outside the
    handoff: a grant field it can't read, a deletion that may take a grant
    with it, or a change that stops IAM honouring one. Each would stop every
    caller's handoff at step 3 or 5."""
    try:
        unresolved = analyse(plan, SHARED, detached)[1]
    except Unresolved as e:
        return [f"the guard can't read the plan's grants: {e}"]
    problems = [f"the guard can't tell whether {a} keeps {SHARED}'s grants" for a in unresolved]
    problems += [f"the guard refuses deleting or replacing {a}" for a in deleted_targets(plan, SHARED, detached)]
    problems += [f"the guard refuses deleting or replacing {a}" for a in deleted_containers(plan)]
    problems += [f"the guard refuses weakening {a}" for a in weakened_identity(plan, SHARED)]
    return problems


def forgotten(applied):
    """The grants of SHARED the handoff's forgotten entries hold, as step 5's
    --detached record gives them to the guard."""
    member = f"serviceAccount:{SHARED}"
    return frozenset().union(*(grants(applied[a], None, member) for a in HANDOFF if a in applied))


def check_second(applied, plan):
    detached = forgotten(applied)
    try:
        revoked = sorted(analyse(plan, SHARED, detached)[0])
    except Unresolved as e:
        revoked, problems = [], [f"the guard can't read the plan's grants: {e}"]
    else:
        problems = []
    problems += [f"revokes {a}, a grant the handoff forgot or still needs" for a in revoked]
    problems += refused(plan, detached)
    problems += check_opt_in(plan)
    resources = {rc["address"]: rc for rc in plan.get("resource_changes", [])}
    for address, _ in sorted(RECONCILER_OBSERVABILITY):
        held = applied.get(address)
        if not held:
            problems.append(f"{APPLIED_RUN} holds no {address}")
            continue
        want = tuple(held.get(k) for k in ("project", "role", "member"))
        rc = resources.get(address)
        if not rc:
            problems.append(f"no planned change for {address}, which must keep {want}")
            continue
        change = rc["change"]
        if "delete" in change["actions"] or "create" in change["actions"]:
            problems.append(f"{address} plans {change['actions']}, which drops the reconciler's {want[1]} for a moment or for good")
        for side in ("before", "after"):
            got = tuple((change.get(side) or {}).get(k) for k in ("project", "role", "member"))
            if got != want:
                problems.append(f"{address} {side} is {got}, want {want} as {APPLIED_RUN} holds it")
    return problems


def check_opt_in(plan):
    """The guard first proves a plan is this queue's opt-in, from the
    module's service and account addresses. terraform test records no plan's
    completeness, so that one fact is supplied here."""
    return [f"the guard would refuse the opt-in: {p}" for p in opt_in_problems(dict(plan, complete=True), SHARED, ".")]


def check_account_step(plan):
    """Step 1's targeted plan over an existing queue's state must pass
    --create-account, and must plan the account's ID suffix beside it, so a
    fixture that stops planning the suffix can't pass this by accident."""
    problems = [f"--create-account would refuse step 1: {p}" for p in account_step_problems(plan, ".")]
    creates = sorted(rc["address"] for rc in plan.get("resource_changes", [])
                     if (rc.get("change") or {}).get("actions") == ["create"])
    if creates != ["google_service_account.dispatcher[0]", "random_string.dispatcher[0]"]:
        problems.append(f"step 1 plans the creates {creates}, want the account and its ID suffix")
    return problems


def check_handoff(plan):
    got = revocations(plan, SHARED)
    problems = [f"revokes a grant of {SHARED} the handoff doesn't forget: {a}" for a in got if a not in HANDOFF]
    problems += [f"the handoff forgets {a}, which the opt-in no longer revokes" for a in HANDOFF if a not in got]
    problems += refused(plan)

    return problems


def check(run, plan):
    dispatcher, reconciler, grants = EXPECTED[run]
    resources = {rc["address"]: rc for rc in plan.get("resource_changes", [])}
    problems = []
    for address, want in ((DISPATCHER_SERVICE, dispatcher), (RECONCILER_SERVICE, reconciler)):
        after = (resources.get(address) or {}).get("change", {}).get("after") or {}
        got = (after.get("template") or [{}])[0].get("service_account")
        if got != want:
            problems.append(f"{address} runs as {got!r}, want {want!r}")
    found = {account: set() for account in (SHARED, DEDICATED)}
    for address, rc in resources.items():
        if not rc["type"].endswith("_iam_member"):
            continue
        after = rc["change"].get("after") or {}
        for account in found:
            if after.get("member") == f"serviceAccount:{account}":
                found[account].add((address, after.get("role")))
    for account, got in found.items():
        want = grants.get(account, set())
        for address, role in sorted(got - want):
            problems.append(f"unexpected grant to {account}: {role} at {address}")
        for address, role in sorted(want - got):
            problems.append(f"missing grant to {account}: {role} at {address}")
    return problems


def main(argv, stdin):
    selected = ""
    for arg in argv:
        if arg.startswith("--filter="):
            selected = arg[len("--filter="):]
        else:
            print(f"unknown argument {arg!r}", file=sys.stderr)
            return 2
    if not os.path.isfile(TEST_FILE):
        print(f"{TEST_FILE} is missing: rename it here too", file=sys.stderr)
        return 1
    if selected and selected != TEST_FILE:
        print(f"{TEST_FILE}: not selected ({selected}); nothing to check")
        return 0
    seen, problems, states, second = set(), [], {}, None
    for line in stdin:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("@testfile") != TEST_FILE:
            continue
        run = event.get("@testrun")
        if event.get("type") == "test_state" and run in REQUIRED_STATES:
            states[run] = managed(event["test_state"].get("root_module") or {})
            continue
        if event.get("type") != "test_plan":
            continue
        if run not in REQUIRED:
            continue
        seen.add(run)
        if run == SECOND_RUN:
            second = event["test_plan"]
            continue
        if run == HANDOFF_RUN:
            judge = check_handoff(event["test_plan"]) + check_opt_in(event["test_plan"])
        elif run == ACCOUNT_STEP_RUN:
            judge = check_account_step(event["test_plan"])
        else:
            judge = check(run, event["test_plan"])
        problems += [f"{run}: {p}" for p in judge]
    problems += [f"{run}: no plan in {TEST_FILE}'s output" for run in sorted(REQUIRED - seen)]
    problems += [f"{run}: no applied state in {TEST_FILE}'s output" for run in sorted(REQUIRED_STATES - set(states))]
    if not REQUIRED_STATES - set(states):
        problems += [f"{DETACHED_RUN}: {p}" for p in check_detached(states[APPLIED_RUN], states[DETACHED_RUN])]
        if second is not None:
            problems += [f"{SECOND_RUN}: {p}" for p in check_second(states[APPLIED_RUN], second)]
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin))
