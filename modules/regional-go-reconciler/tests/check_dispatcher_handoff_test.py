#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Tests check_dispatcher_handoff.py on hand-built plans.

ci/tf-module-test.sh runs this before the module's plan checker, from the
module. A real provider plans a member change as a replacement and the mock
provider as an update, so both are covered.
"""

import atexit
import contextlib
import copy
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import check_dispatcher_handoff as guard  # noqa: E402

ACCOUNT = "shared@p.iam.gserviceaccount.com"
SHARED = f"serviceAccount:{ACCOUNT}"
OTHER = "serviceAccount:dispatcher@p.iam.gserviceaccount.com"


def change(actions, before, after, address="x.y"):
    return {"address": address, "change": {"actions": actions, "before": before, "after": after}}


def revoked(*changes):
    return guard.revocations({"resource_changes": list(changes)}, ACCOUNT)


class Revocations(unittest.TestCase):
    def test_a_member_moved_to_another_account_is_revoked(self):
        self.assertEqual(revoked(change(["update"], {"member": SHARED}, {"member": OTHER})), ["x.y"])

    def test_a_replacement_is_revoked_even_for_the_same_member(self):
        self.assertEqual(revoked(change(["delete", "create"], {"member": SHARED}, {"member": SHARED})), ["x.y"])

    def test_a_delete_is_revoked(self):
        self.assertEqual(revoked(change(["delete"], {"member": SHARED}, None)), ["x.y"])

    def test_a_binding_dropping_the_account_is_revoked(self):
        self.assertEqual(revoked(change(["update"], {"members": [SHARED, OTHER]}, {"members": [OTHER]})), ["x.y"])

    def test_a_policy_dropping_the_account_is_revoked(self):
        before = {"policy_data": json.dumps({"bindings": [{"role": "roles/a", "members": [SHARED]}]})}
        self.assertEqual(revoked(change(["update"], before, {"policy_data": "{}"})), ["x.y"])

    def test_a_policy_keeping_one_role_and_dropping_another_is_revoked(self):
        def policy(*roles):
            bindings = [{"role": r, "members": [SHARED]} for r in roles]
            return {"project": "p", "policy_data": json.dumps({"bindings": bindings})}
        before = policy("roles/monitoring.metricWriter", "roles/cloudtrace.agent")
        after = policy("roles/cloudtrace.agent")
        self.assertEqual(revoked(change(["update"], before, after)), ["x.y"])

    def test_a_policy_moving_the_account_under_a_condition_is_revoked(self):
        binding = {"role": "roles/a", "members": [SHARED]}
        before = {"policy_data": json.dumps({"bindings": [binding]})}
        after = {"policy_data": json.dumps({"bindings": [dict(binding, condition={"expression": "false", "title": "t"})]})}
        self.assertEqual(revoked(change(["update"], before, after)), ["x.y"])

    def test_a_member_whose_role_changes_in_place_is_revoked(self):
        self.assertEqual(revoked(change(["update"], {"member": SHARED, "role": "a"}, {"member": SHARED, "role": "b"})), ["x.y"])

    def test_a_member_moved_to_another_project_is_revoked(self):
        before = {"member": SHARED, "role": "a", "project": "p"}
        self.assertEqual(revoked(change(["update"], before, dict(before, project="q"))), ["x.y"])

    def test_an_unchanged_grant_is_kept(self):
        self.assertEqual(revoked(change(["no-op"], {"member": SHARED}, {"member": SHARED})), [])

    def test_an_in_place_update_that_keeps_the_member_is_kept(self):
        self.assertEqual(revoked(change(["update"], {"member": SHARED, "role": "a"}, {"member": SHARED, "role": "a"})), [])

    def test_a_new_grant_is_not_a_revocation(self):
        self.assertEqual(revoked(change(["create"], None, {"member": SHARED})), [])

    def test_a_moved_entry_is_named_where_state_holds_it(self):
        moved = change(["update"], {"member": SHARED}, {"member": OTHER}, address="m[0].r[0]")
        moved["previous_address"] = "m.r"
        plan = {"resource_changes": [moved]}
        self.assertEqual(guard.revocations(plan, ACCOUNT, in_state=True), ["m.r"])
        self.assertEqual(guard.revocations(plan, ACCOUNT), ["m[0].r[0]"])

    def test_another_accounts_grant_is_ignored(self):
        self.assertEqual(revoked(change(["delete"], {"member": OTHER}, None)), [])


class Unresolved(unittest.TestCase):
    def analyse(self, *changes):
        return guard.analyse({"resource_changes": list(changes)}, ACCOUNT)

    def test_a_role_unknown_at_plan_is_unresolved(self):
        rc = change(["update"], {"member": SHARED, "role": "a"}, {"member": SHARED})
        rc["change"]["after_unknown"] = {"role": True}
        self.assertEqual(self.analyse(rc)[1], ["x.y"])

    def test_a_policy_unknown_at_plan_is_unresolved(self):
        before = {"policy_data": json.dumps({"bindings": [{"role": "roles/a", "members": [SHARED]}]})}
        rc = change(["update"], before, {})
        rc["change"]["after_unknown"] = {"policy_data": True}
        self.assertEqual(self.analyse(rc)[1], ["x.y"])

    def test_a_policy_that_does_not_parse_is_unresolved(self):
        before = {"policy_data": json.dumps({"bindings": [{"role": "roles/a", "members": [SHARED]}]})}
        self.assertEqual(self.analyse(change(["update"], before, {"policy_data": "not json"}))[1], ["x.y"])

    def test_an_unknown_field_on_a_new_grant_of_another_account_is_ignored(self):
        rc = change(["create"], None, {"member": OTHER})
        rc["change"]["after_unknown"] = {"role": True}
        self.assertEqual(self.analyse(rc)[1], [])


MODULE = "module.queue"
TMP = tempfile.mkdtemp()
atexit.register(shutil.rmtree, TMP)


DEDICATED = "dispatcher-ab12@p.iam.gserviceaccount.com"


def record(*grants, account=ACCOUNT, module=MODULE, dispatcher=DEDICATED, name="detached.json"):
    """A record of forgotten grants, as --record writes it, at a new path."""
    path = os.path.join(TMP, name)
    with open(path, "w") as f:
        json.dump({"account": account, "module": module, "dispatcher": dispatcher, "grants": list(grants)}, f)
    return path


QUEUE_WRITER = {"scope": [["bucket", "q-queue"]], "role": "roles/storage.objectUser", "condition": None}
# A plan that revokes nothing is a replan after step 4, so it takes the record
# step 3 wrote. This one holds a grant none of the plans below touch.
# A run that lists entries to forget writes the record first, so every run
# here names one to write: the same file, which a listing run grows in place.
# setUp writes it afresh for each test.
UNRELATED = {"scope": [["bucket", "unrelated"]], "role": "roles/storage.objectViewer", "condition": None}
ARGS = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(UNRELATED, name="unrelated.json"),
        "--record=" + os.path.join(TMP, "unrelated.json")]


class FreshRecord(unittest.TestCase):
    def setUp(self):
        record(UNRELATED, name="unrelated.json")

def first_run(prefix):
    """The two entries every first opt-in under prefix revokes."""
    return [f'{prefix}google_storage_bucket_iam_member.queue-writers["extra-0"]',
            f'{prefix}module.dispatcher-calls-target["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls']


# The dispatcher entries of MODULE, in current and legacy state addresses.
HANDOFF = [
    f"{MODULE}.module.dispatcher-service[0].module.this.google_project_iam_member.metrics-writer[0]",
    f"{MODULE}.module.dispatcher-service.module.this.google_project_iam_member.trace-writer",
    f"{MODULE}.module.dispatcher-service[0].module.this.google_project_iam_member.observability[0]",
    f'{MODULE}.module.dispatcher-calls-target["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls',
    f'{MODULE}.module.workqueue[0].module.dispatcher-calls-error-broker["us-east4"].google_cloud_run_v2_service_iam_member.authorize-calls',
    f'{MODULE}.google_storage_bucket_iam_member.queue-writers["extra-0"]',
    f"{MODULE}.google_storage_bucket_iam_member.queue-writers[2]",
]


REGIONS = ("us-central1", "us-east4")


def opt_in(module=MODULE, account=ACCOUNT, complete=True, regions=REGIONS, moves=True):
    """The resource changes of module's dispatcher opt-in, planned after the
    README's first step created the account: the reconciler stays on account,
    and the dispatcher moves from it to the account's email, read from state."""
    prefix = "" if module == "." else module + "."
    changes = [{"address": prefix + "google_service_account.dispatcher[0]",
                "change": {"actions": ["no-op"], "before": {"email": DEDICATED}, "after": {"email": DEDICATED},
                           "after_unknown": {}}}]
    for region in regions:
        changes.append({
            "address": f'{prefix}module.reconciler[0].module.this.google_cloud_run_v2_service.this["{region}"]',
            "change": {"actions": ["no-op"],
                       "before": {"template": [{"service_account": account}]},
                       "after": {"template": [{"service_account": account}]}, "after_unknown": {}}})
        after, later = ({"template": [{"service_account": DEDICATED}]}, {}) if moves else (
            {"template": [{"service_account": account}]}, {})
        changes.append({
            "address": f'{prefix}module.dispatcher-service[0].module.this.google_cloud_run_v2_service.this["{region}"]',
            "change": {"actions": ["update"], "before": {"template": [{"service_account": account}]},
                       "after": after, "after_unknown": later}})
    return {"complete": complete, "errored": False, "resource_changes": changes}


def inside(plan, argv):
    """plan with each change written at the root moved into MODULE when argv
    checks MODULE. The check refuses any write outside the queue's module
    (writes_outside), so the grant analysis these tests exercise applies to
    the queue's own resources; test_a_write_outside_the_module_is_refused
    covers the root."""
    if f"--module={MODULE}" not in argv or not isinstance(plan.get("resource_changes"), list):
        return plan
    plan = copy.deepcopy(plan)
    for rc in plan["resource_changes"]:
        for key in ("address", "previous_address"):
            if isinstance(rc.get(key), str) and not rc[key].startswith("module."):
                rc[key] = f"{MODULE}.{rc[key]}"
    return plan


def deleted(*addresses, module=MODULE):
    plan = opt_in(module)
    plan["resource_changes"] += [change(["delete"], {"member": SHARED}, None, address=a) for a in addresses]
    return plan


class Command(FreshRecord):
    def main(self, argv, plan):
        # Each call checks one plan against ARGS's record as setUp wrote it,
        # not as an earlier listing run in the same test grew it.
        record(UNRELATED, name="unrelated.json")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            return guard.main(argv, io.StringIO(json.dumps(inside(plan, argv))))

    def test_the_dispatchers_entries_are_listed_to_forget(self):
        for address in HANDOFF:
            self.assertEqual(self.main(ARGS, deleted(address)), 1, address)
        self.assertEqual(self.main(ARGS, deleted(*HANDOFF)), 1)

    def test_the_opt_in_with_nothing_revoked_passes(self):
        self.assertEqual(self.main(ARGS, opt_in()), 0)

    def test_an_action_the_handoff_plan_invokes_is_refused(self):
        for field, invocation in UNSHOWN_INVOCATIONS:
            self.assertEqual(self.main(ARGS, dict(opt_in(), **{field: [invocation]})), 3, field)

    def test_a_replaced_or_removed_dispatcher_service_is_refused(self):
        # A -replace keeps both accounts right, but deleting the service drops
        # its traffic pin on the revision that still runs as the shared account.
        for actions in (["delete", "create"], ["create", "delete"], ["delete"]):
            plan = opt_in()
            for rc in plan["resource_changes"]:
                if "dispatcher-service" in rc["address"] and "us-east4" in rc["address"]:
                    rc["change"]["actions"] = actions
                    if actions == ["delete"]:
                        rc["change"]["after"] = None
            with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
                status = guard.main(ARGS, io.StringIO(json.dumps(plan)))
            self.assertEqual(status, 4, actions)
            self.assertIn("traffic pin", err.getvalue(), actions)

    def test_a_wrong_account_is_refused(self):
        self.assertEqual(self.main([f"--account=x@p.iam.gserviceaccount.com", f"--module={MODULE}"], opt_in()), 4)

    def test_a_wrong_module_is_refused(self):
        self.assertEqual(self.main([f"--account={ACCOUNT}", "--module=module.other-queue"], opt_in()), 4)

    def test_a_targeted_plan_is_refused(self):
        self.assertEqual(self.main(ARGS, opt_in(complete=False)), 4)

    def test_a_plan_without_the_queue_is_refused(self):
        plan = {"complete": True, "resource_changes": [change(["create"], None, {"member": OTHER})]}
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_a_plan_missing_a_regions_dispatcher_is_refused(self):
        plan = opt_in()
        plan["resource_changes"] = [rc for rc in plan["resource_changes"]
                                    if not ("dispatcher-service" in rc["address"] and "us-east4" in rc["address"])]
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_a_dispatcher_left_on_the_shared_account_is_refused(self):
        self.assertEqual(self.main(ARGS, opt_in(moves=False)), 4)

    def created(self, *extra):
        """The opt-in planned with the account still to create: its email,
        and every dispatcher's account, unknown until apply."""
        plan = opt_in()
        for rc in plan["resource_changes"]:
            if rc["address"].endswith("google_service_account.dispatcher[0]"):
                rc["change"] = {"actions": ["create"], "before": None, "after": {}, "after_unknown": {"email": True}}
            if ".module.dispatcher-service[0]." in rc["address"]:
                rc["change"]["after"] = {"template": [{}]}
                rc["change"]["after_unknown"] = {"template": [{"service_account": True}]}
        plan["resource_changes"] += list(extra)
        return plan

    def test_a_dispatcher_on_an_account_unknown_until_apply_is_refused(self):
        status, err = self.output(self.created())
        self.assertEqual(status, 4)
        self.assertIn("create it first with the README's step 1, which plans -target=", err)

    def test_a_dispatcher_that_could_run_as_another_new_account_is_refused(self):
        other = {"address": "google_service_account.other", "type": "google_service_account",
                 "change": {"actions": ["create"], "before": None, "after": {}, "after_unknown": {"email": True}}}
        self.assertEqual(self.main(ARGS, self.created(other)), 4)

    def test_a_dispatcher_moving_to_the_known_dedicated_email_passes(self):
        plan = opt_in()
        for rc in plan["resource_changes"]:
            if rc["address"].endswith("google_service_account.dispatcher[0]"):
                rc["change"]["after"] = {"email": DEDICATED}
                rc["change"]["after_unknown"] = {}
            if ".module.dispatcher-service[0]." in rc["address"]:
                rc["change"]["after"] = {"template": [{"service_account": DEDICATED}]}
                rc["change"]["after_unknown"] = {}
        self.assertEqual(self.main(ARGS, plan), 0)

    def test_a_dispatcher_moving_to_another_known_account_is_refused(self):
        plan = opt_in()
        for rc in plan["resource_changes"]:
            if rc["address"].endswith("google_service_account.dispatcher[0]"):
                rc["change"]["after"] = {"email": DEDICATED}
                rc["change"]["after_unknown"] = {}
            if ".module.dispatcher-service[0]." in rc["address"]:
                rc["change"]["after"] = {"template": [{"service_account": OTHER.removeprefix("serviceAccount:")}]}
                rc["change"]["after_unknown"] = {}
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_a_reconciler_moved_off_the_account_is_refused(self):
        plan = opt_in()
        for rc in plan["resource_changes"]:
            if ".module.reconciler[0]." in rc["address"]:
                rc["change"]["after"] = {"template": [{"service_account": DEDICATED}]}
        self.assertEqual(self.main(ARGS, plan), 4)

    def retry(self, switched=("us-central1",), account_actions=("no-op",), email=DEDICATED,
              after=DEDICATED):
        """The plan after a partial apply: the account exists and the regions
        in switched already run as it; the rest still move from the shared
        account."""
        plan = opt_in()
        for rc in plan["resource_changes"]:
            if rc["address"].endswith("google_service_account.dispatcher[0]"):
                rc["change"] = {"actions": list(account_actions), "before": {"email": email},
                                "after": {"email": email}, "after_unknown": {}}
            if ".module.dispatcher-service[0]." in rc["address"]:
                region = rc["address"].split('"')[1]
                rc["change"]["after"] = {"template": [{"service_account": after}]}
                rc["change"]["after_unknown"] = {}
                if region in switched:
                    rc["change"]["actions"] = ["no-op"]
                    rc["change"]["before"] = {"template": [{"service_account": DEDICATED}]}
        return plan

    def test_a_retry_after_a_partial_apply_passes(self):
        self.assertEqual(self.main(ARGS, self.retry()), 0)

    def test_a_retry_with_every_region_switched_passes(self):
        self.assertEqual(self.main(ARGS, self.retry(switched=REGIONS)), 0)

    def test_a_retry_moving_a_region_to_another_account_is_refused(self):
        self.assertEqual(self.main(ARGS, self.retry(after=OTHER.removeprefix("serviceAccount:"))), 4)

    def test_a_retry_leaving_a_region_on_the_shared_account_is_refused(self):
        plan = self.retry()
        for rc in plan["resource_changes"]:
            if '.module.dispatcher-service[0].' in rc["address"] and "us-east4" in rc["address"]:
                rc["change"]["after"] = {"template": [{"service_account": ACCOUNT}]}
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_a_retry_replacing_the_account_is_refused(self):
        self.assertEqual(self.main(ARGS, self.retry(account_actions=("delete", "create"))), 4)

    def test_a_retry_with_a_region_on_a_third_account_is_refused(self):
        plan = self.retry()
        for rc in plan["resource_changes"]:
            if '.module.dispatcher-service[0].' in rc["address"] and "us-east4" in rc["address"]:
                rc["change"]["before"] = {"template": [{"service_account": OTHER.removeprefix("serviceAccount:")}]}
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_an_account_at_another_address_is_not_the_dedicated_one(self):
        plan = self.retry()
        for rc in plan["resource_changes"]:
            if rc["address"].endswith("google_service_account.dispatcher[0]"):
                rc["address"] = "module.other-queue.google_service_account.dispatcher[0]"
        self.assertEqual(self.main(ARGS, plan), 4)

    def test_an_unresolved_grant_stops_it(self):
        plan = opt_in()
        rc = change(["update"], {"member": SHARED, "role": "a"}, {"member": SHARED})
        rc["change"]["after_unknown"] = {"role": True}
        plan["resource_changes"].append(rc)
        self.assertEqual(self.main(ARGS, plan), 3)

    def output(self, plan):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            status = guard.main(ARGS, io.StringIO(json.dumps(plan)))
        return status, err.getvalue()

    def test_a_broker_grant_another_queue_holds_is_kept_at_step_7(self):
        def broker(queue, actions, after):
            return {"address": f'{queue}.module.dispatcher-calls-error-broker["us-central1"].google_cloud_run_v2_service_iam_member.authorize-calls',
                    "change": {"actions": actions,
                               "before": {"project": "p", "location": "us-central1", "name": "broker",
                                          "role": "roles/run.invoker", "member": SHARED},
                               "after": after, "after_unknown": {}}}
        grant = {"project": "p", "location": "us-central1", "name": "broker", "role": "roles/run.invoker", "member": SHARED}
        plan = opt_in()
        plan["resource_changes"] += [broker(MODULE, ["delete"], None), broker("module.other-queue", ["no-op"], grant)]
        status, err = self.output(plan)
        self.assertEqual(status, 1)
        self.assertIn("keep the live grant, still held by module.other-queue", err)

    def test_a_broker_grant_a_queue_outside_the_plan_may_hold_is_only_a_candidate(self):
        # Another workspace's queue on the same account, region and broker
        # holds the same live binding, but this plan can't see it.
        broker = (f'{MODULE}.module.dispatcher-calls-error-broker["us-central1"]'
                  '.google_cloud_run_v2_service_iam_member.authorize-calls')
        grant = {"project": "p", "location": "us-central1", "name": "broker", "role": "roles/run.invoker", "member": SHARED}
        plan = opt_in()
        plan["resource_changes"].append(change(["delete"], grant, None, address=broker))
        status, err = self.output(plan)
        self.assertEqual(status, 1)
        self.assertIn("a candidate to remove by hand, once nothing outside this plan uses it", err)
        self.assertNotIn("remove the live grant by hand", err)

    def test_a_grant_no_one_else_holds_is_removed_at_step_7(self):
        status, err = self.output(deleted(HANDOFF[5]))
        self.assertEqual(status, 1)
        self.assertIn("step 7: a candidate to remove by hand, once nothing outside this plan uses it", err)

    def test_a_revoked_caller_grant_beside_a_valid_handoff_stops_it(self):
        signer = "google_kms_crypto_key_iam_member.shared_signs"
        self.assertEqual(self.main(ARGS, deleted(*HANDOFF, signer)), 3)
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            guard.main(ARGS, io.StringIO(json.dumps(deleted(*HANDOFF, signer))))
        self.assertNotIn("terraform state rm", err.getvalue())

    def test_another_queues_dispatcher_entries_stop_it(self):
        other = "module.other-queue.module.dispatcher-service[0].module.this.google_project_iam_member.metrics-writer[0]"
        self.assertEqual(self.main(ARGS, deleted(HANDOFF[0], other)), 3)

    def test_the_receiver_and_dispatcher_queue_writers_are_not_handed_over(self):
        for key in ('["receiver"]', '["dispatcher"]', "[0]", "[1]"):
            address = f"{MODULE}.google_storage_bucket_iam_member.queue-writers{key}"
            self.assertEqual(self.main(ARGS, deleted(address)), 3, address)

    def test_a_lookalike_suffix_stops_it(self):
        address = HANDOFF[0] + ".extra"
        self.assertEqual(self.main(ARGS, deleted(address)), 3)

    def test_the_reconciler_services_grant_stops_the_handoff(self):
        for module, address in (
            ("module.reconciler", "module.reconciler.module.reconciler[0].module.this.google_project_iam_member.metrics-writer[0]"),
            ("module.q", "module.q.module.reconciler.module.this.google_project_iam_member.metrics-writer"),
            (".", "module.reconciler[0].module.this.google_project_iam_member.trace-writer[0]"),
        ):
            argv = [f"--account={ACCOUNT}", f"--module={module}"]
            self.assertEqual(self.main(argv, deleted(address, module=module)), 3, address)

    def test_a_caller_named_reconciler_lists_its_dispatcher_entries(self):
        address = "module.reconciler.module.dispatcher-service[0].module.this.google_project_iam_member.metrics-writer[0]"
        path = os.path.join(TMP, "caller-reconciler.json")
        if os.path.exists(path):
            os.remove(path)
        argv = [f"--account={ACCOUNT}", "--module=module.reconciler", f"--record={path}"]
        plan = deleted(address, *first_run("module.reconciler."), module="module.reconciler")
        self.assertEqual(self.main(argv, plan), 1)

    def test_the_module_as_root_lists_its_dispatcher_entries(self):
        path = os.path.join(TMP, "root.json")
        if os.path.exists(path):
            os.remove(path)
        self.assertEqual(self.main([f"--account={ACCOUNT}", "--module=.", f"--record={path}"],
                                   deleted(*first_run(""), module=".")), 1)

    def binding_beside_the_reconciler(self, resource):
        """The opt-in with the reconciler's metricWriter member planned as a
        no-op and resource, an authoritative write, added beside it."""
        grant = {"project": "p", "role": "roles/monitoring.metricWriter", "member": SHARED, "condition": []}
        plan = opt_in()
        plan["resource_changes"] += [
            change(["no-op"], grant, grant,
                   address=f"{MODULE}.module.reconciler[0].module.this.google_project_iam_member.metrics-writer[0]"),
            resource,
        ]
        return plan

    def new_binding(self, after, after_unknown=None, kind="google_project_iam_binding", mode="managed"):
        """A binding or policy write on an existing resource that adds after's
        members to a prior state listing none: an update that keeps every live
        member, which the check can judge by its direct grants. A create on an
        existing resource is refused outright (CreateOnExisting)."""
        before = dict(after, members=[]) if "members" in after else dict(after)
        if "policy_data" in after:
            before["policy_data"] = json.dumps({"bindings": []})
        return {"address": f"{kind}.writers", "type": kind, "mode": mode,
                "change": {"actions": ["update"], "before": before, "after": after,
                           "after_unknown": after_unknown or {}}}

    def test_a_new_binding_dropping_a_grant_held_elsewhere_stops_it(self):
        binding = self.new_binding({"project": "p", "role": "roles/monitoring.metricWriter",
                                    "members": [OTHER], "condition": []})
        status, err = self.output(self.binding_beside_the_reconciler(binding))
        self.assertEqual(status, 3)
        self.assertIn("by writing the whole member list of its role", err)
        self.assertIn("google_project_iam_binding.writers", err)
        self.assertNotIn("terraform state rm", err)

    def test_a_new_policy_dropping_a_grant_held_elsewhere_stops_it(self):
        policy = self.new_binding({"project": "p", "policy_data": json.dumps(
            {"bindings": [{"role": "roles/cloudtrace.agent", "members": [SHARED]}]})}, kind="google_project_iam_policy")
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(policy)), 3)

    def test_a_new_binding_keeping_the_account_passes(self):
        binding = self.new_binding({"project": "p", "role": "roles/monitoring.metricWriter",
                                    "members": [OTHER, SHARED], "condition": []})
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(binding)), 0)

    def test_a_new_binding_for_another_role_or_scope_passes(self):
        for after in ({"project": "p", "role": "roles/cloudtrace.agent", "members": [OTHER], "condition": []},
                      {"project": "q", "role": "roles/monitoring.metricWriter", "members": [OTHER], "condition": []}):
            self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(self.new_binding(after))), 0, after)

    def test_a_new_binding_on_an_unknown_scope_for_a_held_role_stops_it(self):
        binding = self.new_binding({"role": "roles/monitoring.metricWriter", "members": [OTHER], "condition": []},
                                   after_unknown={"project": True})
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(binding)), 3)

    def new_policy(self, bindings, project="p"):
        return self.new_binding({"project": project, "policy_data": json.dumps({"bindings": bindings})},
                                kind="google_project_iam_policy")

    def test_a_new_policy_keeping_only_a_conditional_grant_stops_it(self):
        condition = {"title": "not-writes", "expression": "false"}
        policy = self.new_policy([{"role": "roles/monitoring.metricWriter", "members": [SHARED],
                                   "condition": condition}])
        status, err = self.output(self.binding_beside_the_reconciler(policy))
        self.assertEqual(status, 3)
        self.assertIn("google_project_iam_policy.writers", err)

    def test_a_new_policy_keeping_the_unconditional_grant_passes(self):
        policy = self.new_policy([{"role": "roles/monitoring.metricWriter", "members": [SHARED]}])
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(policy)), 0)

    def test_a_new_conditional_binding_leaves_the_unconditional_members(self):
        binding = self.new_binding({"project": "p", "role": "roles/monitoring.metricWriter", "members": [OTHER],
                                    "condition": [{"title": "t", "expression": "false", "description": None}]})
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(binding)), 0)

    def test_a_new_binding_under_the_held_condition_dropping_the_account_stops_it(self):
        condition = {"title": "t", "expression": "request.time < timestamp('2030-01-01T00:00:00Z')"}
        plan = self.binding_beside_the_reconciler(self.new_binding(
            {"project": "p", "role": "roles/monitoring.metricWriter", "members": [OTHER],
             "condition": [dict(condition, description="")]}))
        held = plan["resource_changes"][-2]["change"]
        held["before"] = held["after"] = dict(held["before"], condition=[condition])
        self.assertEqual(self.main(ARGS, plan), 3)

    def test_a_new_policy_naming_the_project_another_way_stops_it(self):
        policy = self.new_policy([{"role": "roles/cloudtrace.agent", "members": [SHARED]}], project="projects/p")
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(policy)), 3)

    def test_a_new_service_policy_naming_the_service_by_its_full_name_stops_it(self):
        held = {"project": "p", "location": "us-central1", "name": "broker",
                "role": "roles/run.invoker", "member": SHARED, "condition": []}
        plan = opt_in()
        plan["resource_changes"] += [
            change(["no-op"], held, held, address="google_cloud_run_v2_service_iam_member.broker"),
            self.new_binding({"location": None, "project": None,
                              "service": "projects/p/locations/us-central1/services/broker",
                              "policy_data": json.dumps({"bindings": []})},
                             kind="google_cloud_run_service_iam_policy"),
        ]
        self.assertEqual(self.main(ARGS, plan), 3)

    def invoker_beside(self, binding_after):
        """The opt-in with the shared account's invoker member on q-rec, by its
        full name, planned as a no-op, and a new invoker binding after it."""
        held = {"project": "p", "location": "us-central1", "name": "projects/p/locations/us-central1/services/q-rec",
                "role": "roles/run.invoker", "member": SHARED, "condition": []}
        plan = opt_in()
        plan["resource_changes"] += [
            change(["no-op"], held, held, address="google_cloud_run_v2_service_iam_member.q-rec"),
            self.new_binding(dict({"role": "roles/run.invoker", "members": [f"serviceAccount:{DEDICATED}"],
                                   "condition": []}, **binding_after),
                             kind="google_cloud_run_service_iam_binding"),
        ]
        return plan

    def test_a_new_binding_naming_the_service_project_location_name_stops_it(self):
        status, err = self.output(self.invoker_beside(
            {"project": "p", "location": "us-central1", "service": "p/us-central1/q-rec"}))
        self.assertEqual(status, 3)
        self.assertIn("google_cloud_run_service_iam_binding.writers", err)

    def test_a_new_binding_naming_the_service_location_name_stops_it(self):
        status, err = self.output(self.invoker_beside(
            {"project": "p", "location": None, "service": "us-central1/q-rec"}))
        self.assertEqual(status, 3)
        self.assertIn("google_cloud_run_service_iam_binding.writers", err)

    def test_a_new_binding_leaving_project_and_location_to_the_provider_stops_it(self):
        status, err = self.output(self.invoker_beside({"project": None, "location": None, "service": "q-rec"}))
        self.assertEqual(status, 3)
        self.assertIn("google_cloud_run_service_iam_binding.writers", err)

    def test_a_new_binding_on_a_service_name_that_does_not_parse_stops_it(self):
        self.assertEqual(self.main(ARGS, self.invoker_beside(
            {"project": "p", "location": "us-central1", "service": "a/p/us-central1/q-rec"})), 3)

    def test_a_no_op_v1_member_on_another_service_passes(self):
        # The v1 provider stores the service as v1/projects/.../services/name.
        other = {"project": "p", "location": "us-central1",
                 "service": "v1/projects/p/locations/us-central1/services/other",
                 "role": "roles/run.invoker", "member": OTHER, "condition": []}
        plan = self.invoker_beside({"project": "p", "location": "us-central1", "service": "p/us-central1/other"})
        plan["resource_changes"].append(
            change(["no-op"], other, other, address="google_cloud_run_service_iam_member.other"))
        self.assertEqual(self.main(ARGS, plan), 0)

    def test_a_v1_member_and_a_v2_binding_on_one_service_stop_it(self):
        held = {"project": "p", "location": "us-central1",
                "service": "v1/projects/p/locations/us-central1/services/q-rec",
                "role": "roles/run.invoker", "member": SHARED, "condition": []}
        plan = opt_in()
        plan["resource_changes"] += [
            change(["no-op"], held, held, address="google_cloud_run_service_iam_member.q-rec"),
            self.new_binding({"project": "p", "location": "us-central1",
                              "name": "projects/p/locations/us-central1/services/q-rec",
                              "role": "roles/run.invoker", "members": [f"serviceAccount:{DEDICATED}"],
                              "condition": []}, kind="google_cloud_run_v2_service_iam_binding"),
        ]
        status, err = self.output(plan)
        self.assertEqual(status, 3)
        self.assertIn("google_cloud_run_v2_service_iam_binding.writers", err)

    def test_a_new_binding_on_another_service_passes(self):
        self.assertEqual(self.main(ARGS, self.invoker_beside(
            {"project": "p", "location": "us-central1", "service": "p/us-central1/other"})), 0)

    def test_a_new_binding_on_a_project_named_by_number_stops_it(self):
        binding = self.new_binding({"project": "123456789", "role": "roles/monitoring.metricWriter",
                                    "members": [OTHER], "condition": []})
        status, err = self.output(self.binding_beside_the_reconciler(binding))
        self.assertEqual(status, 3)
        self.assertIn("can't tell whether google_project_iam_binding.writers keeps", err)

    def test_two_writes_deciding_one_grant_stop_it(self):
        after = {"project": "p", "role": "roles/monitoring.metricWriter", "members": [OTHER, SHARED],
                 "condition": []}
        plan = self.binding_beside_the_reconciler(self.new_binding(after))
        plan["resource_changes"].append(dict(self.new_binding(after), address="google_project_iam_binding.again"))
        self.assertEqual(self.main(ARGS, plan), 3)

    def test_a_binding_data_source_is_not_a_write(self):
        binding = self.new_binding({"project": "p", "role": "roles/monitoring.metricWriter",
                                    "members": [OTHER], "condition": []}, mode="data")
        self.assertEqual(self.main(ARGS, self.binding_beside_the_reconciler(binding)), 0)

    def test_input_that_is_not_a_plan_is_refused(self):
        self.assertEqual(self.main(ARGS, {"format_version": "1.0"}), 2)

    def test_a_missing_account_is_refused(self):
        self.assertEqual(self.main([f"--module={MODULE}"], {"resource_changes": []}), 2)

    def test_a_missing_module_is_refused(self):
        self.assertEqual(self.main([f"--account={ACCOUNT}"], {"resource_changes": []}), 2)


# An action invocation as `terraform show -json` writes one, planned and
# deferred, and a deferred resource change.
INVOCATION = {"address": "action.google_maintenance.run", "type": "google_maintenance", "name": "run",
              "provider_name": "registry.terraform.io/hashicorp/google",
              "lifecycle_action_trigger": {"triggering_resource_address": f"{MODULE}.google_service_account.dispatcher[0]",
                                           "action_trigger_event": "AfterCreate", "action_trigger_block_index": 0,
                                           "actions_list_index": 0}}
UNSHOWN_INVOCATIONS = (
    ("action_invocations", INVOCATION),
    ("deferred_action_invocations", {"reason": "deferred_prereq", "action_invocation": INVOCATION}),
    ("deferred_changes", {"reason": "provider_config_unknown",
                          "resource_change": {"address": "google_storage_bucket.later", "change": {"actions": ["create"]}}}),
)


class AccountStep(unittest.TestCase):
    """--create-account on step 1's targeted plan, before it is applied."""

    ACCOUNT_ADDRESS = f"{MODULE}.google_service_account.dispatcher[0]"

    def plan(self, *extra, actions=("create",)):
        account = {"address": self.ACCOUNT_ADDRESS, "type": "google_service_account",
                   "change": {"actions": list(actions), "before": None, "after": {}, "after_unknown": {"email": True}}}
        return {"complete": False, "resource_changes": [account, *extra]}

    def run_guard(self, plan, argv=("--create-account", f"--module={MODULE}")):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            status = guard.main(list(argv), io.StringIO(json.dumps(plan)))
        return status, err.getvalue()

    def suffix(self, address=f"{MODULE}.random_string.dispatcher[0]", actions=("create",), kind="random_string"):
        return {"address": address, "type": kind,
                "change": {"actions": list(actions), "before": None, "after": {}, "after_unknown": {"result": True}}}

    def test_the_account_with_its_id_suffix_passes(self):
        # The account's account_id reads random_string.dispatcher[0], which
        # has no instance before the opt-in, so -target plans both creates.
        self.assertEqual(self.run_guard(self.plan(self.suffix()))[0], 0)

    def test_another_suffix_or_a_suffix_change_is_refused(self):
        for rc in (self.suffix(f"{MODULE}.random_string.bucket_suffix[0]"),
                   self.suffix("module.other.random_string.dispatcher[0]"),
                   self.suffix("random_string.dispatcher[0]"),
                   self.suffix(actions=("delete", "create")),
                   self.suffix(kind="random_password")):
            status, err = self.run_guard(self.plan(rc))
            self.assertEqual(status, 3, (rc, err))

    def test_a_plan_creating_only_the_account_passes(self):
        read = {"address": "data.google_project.this", "change": {"actions": ["read"]}}
        unchanged = {"address": "google_project_service.run", "change": {"actions": ["no-op"]}}
        self.assertEqual(self.run_guard(self.plan(read, unchanged))[0], 0)

    def test_a_pending_write_a_dependency_pulls_in_stops_before_apply(self):
        # A queue module with depends_on = [google_project_default_service_accounts.this]
        # puts that resource's pending create in the targeted plan; applying
        # it would disable the account the old revision and the reconciler
        # run as before any handoff plan is checked.
        disable = {"address": "google_project_default_service_accounts.this",
                   "type": "google_project_default_service_accounts",
                   "change": {"actions": ["create"], "before": None, "after": {"action": "DISABLE"}}}
        status, err = self.run_guard(self.plan(disable))
        self.assertEqual(status, 3, err)
        self.assertIn("writes google_project_default_service_accounts.this", err)
        self.assertIn("stop: apply nothing", err)
        for actions in (["update"], ["delete"], ["delete", "create"]):
            other = {"address": f"{MODULE}.google_storage_bucket.queue", "change": {"actions": actions}}
            self.assertEqual(self.run_guard(self.plan(other))[0], 3, actions)

    def test_an_action_the_plan_invokes_stops_before_apply(self):
        # An after_create trigger on the account (a caller's local copy of
        # the module) puts its action in the targeted plan with no resource
        # change beside the account's create.
        for field, invocation in UNSHOWN_INVOCATIONS:
            status, err = self.run_guard(dict(self.plan(), **{field: [invocation]}))
            self.assertEqual(status, 3, (field, err))
            self.assertIn(field, err)

    def test_a_state_operation_stops_before_apply(self):
        # Step 1 creates; a move, import or forget, at another address or the
        # account's own, changes state the handoff's plan reads.
        moved = {"address": f"{MODULE}.google_storage_bucket.queue", "previous_address": "google_storage_bucket.old",
                 "change": {"actions": ["no-op"]}}
        imported = {"address": "google_project_default_service_accounts.this",
                    "change": {"actions": ["no-op"], "importing": {"id": "projects/p"}}}
        forgotten = {"address": f"{MODULE}.google_storage_bucket_iam_member.queue-writers[\"extra-0\"]",
                     "change": {"actions": ["forget"]}}
        for rc, want in ((moved, "moves google_storage_bucket.old"), (imported, "imports google_project_default"),
                         (forgotten, "forgets ")):
            status, err = self.run_guard(self.plan(rc))
            self.assertEqual(status, 3, (rc, err))
            self.assertIn(want, err)
        account = self.plan()
        account["resource_changes"][0]["change"]["importing"] = {"id": "x"}
        self.assertEqual(self.run_guard(account)[0], 3)
        account = self.plan()
        account["resource_changes"][0]["previous_address"] = "google_service_account.old"
        self.assertEqual(self.run_guard(account)[0], 3)

    def test_an_unknown_action_list_stops_before_apply(self):
        for actions in ([], None, [None], "create"):
            other = {"address": "google_project_default_service_accounts.this", "change": {"actions": actions}}
            self.assertEqual(self.run_guard(self.plan(other))[0], 3, actions)
            account = self.plan()
            account["resource_changes"][0]["change"]["actions"] = actions
            self.assertEqual(self.run_guard(account)[0], 3, actions)

    def test_a_plan_that_does_not_create_the_account_is_refused(self):
        self.assertEqual(self.run_guard({"resource_changes": []})[0], 3)
        self.assertEqual(self.run_guard(self.plan(actions=("delete", "create")))[0], 3)
        self.assertEqual(self.run_guard(self.plan(), ("--create-account", "--module=module.other"))[0], 3)

    def test_an_errored_plan_is_refused(self):
        self.assertEqual(self.run_guard(dict(self.plan(), errored=True))[0], 3)

    def test_the_handoff_flags_are_refused(self):
        for extra in (f"--account={ACCOUNT}", "--record=x.json", "--detached=x.json"):
            self.assertEqual(self.run_guard(self.plan(), ("--create-account", f"--module={MODULE}", extra))[0], 2)


HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# A stand-in for terraform, gcloud and curl. It logs each call, writes a file
# wherever -out names one and records its directory's mode, prints the file
# $OUT_<tool>_<first argument, other than letters and digits as _> names, and exits 1 when its command line
# starts with $FAIL, after printing, so a pipe's last command sees good input.
STUB = """#!/bin/sh
tool=$(basename "$0")
echo "$tool $*" >>"$LOG"
for a; do case "$a" in -out=*) echo secret >"${a#-out=}"; ls -ld "$(dirname "${a#-out=}")" >>"$MODES";; esac; done
key=$(printf %s "$1" | tr -c 'A-Za-z0-9' _)
eval "out=\\${OUT_${tool}_${key}:-}"
[ -n "$out" ] && cat "$out"
if [ -n "$FAIL" ]; then case "$tool $*" in "$FAIL"*) exit 1;; esac; fi
exit 0
"""


def readme_block(marker):
    """The README's one shell block that contains marker."""
    with open(os.path.join(HERE, "README.md")) as f:
        blocks = [b.split("```", 1)[0] for b in f.read().split("```sh\n")[1:]]
    found = [b for b in blocks if marker in b]
    assert len(found) == 1, (marker, len(found))
    return found[0]


class RunbookBlocks(unittest.TestCase):
    """The README's blocks pasted as written, with terraform, gcloud and curl
    stubbed. A refusal or a failed command must stop a block before anything
    it gates runs, and nothing a block saves may outlive it."""

    def run_block(self, block, outputs, fail="", placeholders=()):
        work = tempfile.mkdtemp(dir=TMP)
        stub, checkout, scratch = (os.path.join(work, d) for d in ("bin", "checkout", "tmp"))
        for d in (stub, checkout, scratch):
            os.mkdir(d)
        for tool in ("terraform", "gcloud", "curl"):
            with open(os.path.join(stub, tool), "w") as f:
                f.write(STUB)
            os.chmod(os.path.join(stub, tool), 0o755)
        env = dict(os.environ, PATH=stub + os.pathsep + os.environ["PATH"], LOG=os.path.join(work, "log"),
                   MODES=os.path.join(work, "modes"), TMPDIR=scratch, FAIL=fail)
        for (tool, verb), value in outputs.items():
            path = os.path.join(work, f"{tool}-{verb}.json")
            with open(path, "w") as f:
                f.write(value if isinstance(value, str) else json.dumps(value))
            env["OUT_" + tool + "_" + re.sub("[^A-Za-z0-9]", "_", verb)] = path
        for name, value in (("<checker dir>", HERE), ("<module>", MODULE),
                            ("<account address>", f"{MODULE}.google_service_account.dispatcher[0]"),
                            ("<var.service_account>", ACCOUNT), *placeholders):
            block = block.replace(name, shlex.quote(value))
        # Every other placeholder, such as <project>, is a word to the stubs.
        block = re.sub(r"<[A-Za-z][^<>\n\"$]*>", "x", block)
        done = subprocess.run(["bash", "-c", block], cwd=checkout, env=env, capture_output=True, text=True,
                              check=False)
        ran = open(env["LOG"]).read().splitlines() if os.path.exists(env["LOG"]) else []
        modes = open(env["MODES"]).read() if os.path.exists(env["MODES"]) else ""
        return done, ran, sorted(os.listdir(checkout)), os.listdir(scratch), modes, checkout

    def applied(self, ran):
        return any(line.startswith("terraform apply ") for line in ran)

    def test_step_1_applies_only_a_plan_the_check_passes(self):
        block = readme_block("--create-account")
        steps = AccountStep()
        disable = {"address": "google_project_default_service_accounts.this",
                   "change": {"actions": ["create"], "after": {"action": "DISABLE"}}}
        cases = (
            (steps.plan(disable), "", False),
            (dict(steps.plan(), action_invocations=[INVOCATION]), "", False),
            # terraform show prints a passing plan, then fails: pipefail
            # stops the apply.
            (steps.plan(), "terraform show", False),
            (steps.plan(), "terraform plan", False),
            (steps.plan(), "", True),
        )
        for plan, fail, want in cases:
            done, ran, checkout, scratch, modes, _ = self.run_block(block, {("terraform", "show"): plan}, fail)
            self.assertEqual(self.applied(ran), want, (fail, ran, done.stderr))
            self.assertEqual(any(line.startswith("terraform show ") for line in ran), fail != "terraform plan", ran)
            self.assertEqual((checkout, scratch), ([], []), ran)
            self.assertTrue(modes.startswith("drwx------"), modes)

    def test_step_3_saves_only_the_record(self):
        block = readme_block("--record=detached.json")
        plan = inside(deleted(*first_run(MODULE + ".")), [f"--module={MODULE}"])
        done, ran, checkout, scratch, modes, _ = self.run_block(block, {("terraform", "show"): plan})
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(self.applied(ran), ran)
        self.assertEqual((checkout, scratch), (["detached.json"], []), ran)
        self.assertTrue(modes.startswith("drwx------"), modes)
        done, ran, checkout, scratch, _, _ = self.run_block(block, {("terraform", "show"): plan}, "terraform show")
        self.assertNotEqual(done.returncode, 0, done.stderr)
        self.assertEqual((checkout, scratch), ([], []), ran)
        self.assertNotIn("terraform state rm", done.stderr)

    def test_step_5_applies_only_a_plan_the_check_passes(self):
        block = readme_block("--detached=detached.json")
        passing = inside(opt_in(), [f"--module={MODULE}"])
        revoking = inside(deleted(*first_run(MODULE + ".")), [f"--module={MODULE}"])
        for plan, fail, want in ((passing, "", True), (passing, "terraform show", False),
                                 (passing, "terraform plan", False), (revoking, "", False)):
            # The record step 3 wrote sits in the checkout, as the README keeps it.
            done, ran, checkout, scratch, modes, _ = self.run_block(
                "cp " + shlex.quote(record(UNRELATED, name="step5.json")) + " detached.json &&\n" + block,
                {("terraform", "show"): plan}, fail)
            self.assertEqual(self.applied(ran), want, (fail, ran, done.stderr))
            self.assertEqual(scratch, [], ran)
            self.assertNotIn("handoff.tfplan", checkout)

    def test_the_unpin_put_needs_a_good_read_and_unpin(self):
        # The cutover tests' service fixture, by path: python3 -I, as CI runs
        # this file, leaves the tests directory off sys.path.
        spec = importlib.util.spec_from_file_location(
            "cutover_fixtures", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_dispatcher_cutover_test.py"))
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)
        NEW, knative = fixtures.NEW, fixtures.knative
        block = readme_block("unpin --revision=")
        pinned = knative(traffic=[{"revisionName": NEW, "percent": 100}])
        cases = (
            # A read that fails after printing a service unpin accepts:
            # pipefail stops the PUT.
            (pinned, "curl -sS", False),
            (pinned, "", True),
            # unpin refuses what the read returned.
            ({"not": "a service"}, "", False),
        )
        for read, fail, put in cases:
            done, ran, checkout, scratch, _, _ = self.run_block(block, {("curl", "-sS"): read}, fail,
                                                                (("<new revision>", NEW),))
            self.assertEqual(any("-X PUT" in line for line in ran), put, (fail, ran, done.stderr))
            self.assertEqual((checkout, scratch), ([], []), ran)

    def test_the_cleanup_exports_do_not_outlive_the_block(self):
        block = readme_block("cleanup --account=")
        for fail in ("", "gcloud run"):
            done, ran, checkout, scratch, _, _ = self.run_block(
                block, {("gcloud", "run"): "[]"}, fail,
                (("<queue project number>", "123456789"), ("<queue region>", "us-central1")))
            self.assertEqual((checkout, scratch), ([], []), ran)
            # The block's --keep-service, filled in, is one the check accepts.
            self.assertEqual(done.returncode, 1 if fail else 0, done.stderr)
            if fail:
                self.assertEqual(sum(line.startswith("gcloud run") for line in ran), 1, ran)

    def test_a_failed_command_stops_the_rest_of_its_block(self):
        # Each block's later commands act on what the earlier ones did: a
        # tag removed while the cron still calls its URL stops dispatching
        # keys whose time has come.
        cases = (
            # Step 2: pin only a revision serving just printed.
            ("check_dispatcher_cutover.py serving", "gcloud run services describe", "gcloud run services update-traffic"),
            # Step 6.1: move the tag only once the job is confirmed on the
            # dispatcher's own URL, and read the tag URL only once it is set.
            ("--update-tags=handoff=", "gcloud scheduler", "gcloud run"),
            ("--update-tags=handoff=", "gcloud run services update-traffic", "gcloud run services describe"),
            # Step 6.3, on exit 3, and step 6.4: move traffic and remove the
            # tag only once the cron job is back on the dispatcher's URL.
            ("--uri=<URL the preflight printed> &&\n        gcloud run services update-traffic <name>-wq-dsp --project=<project> --region=<region> --remove-tags",
             "gcloud scheduler", "gcloud run"),
            ("--to-revisions=<new revision>=100", "gcloud scheduler", "gcloud run"),
        )
        spec = importlib.util.spec_from_file_location(
            "cutover_fixtures", os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_dispatcher_cutover_test.py"))
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)
        serving = fixtures.described([{"revisionName": fixtures.NEW, "percent": 100}])
        job = {"name": "q-wq-x", "state": "ENABLED",
               "httpTarget": {"uri": "https://q-wq-dsp", "oidcToken": {"audience": "https://q-wq-dsp"}}}
        for marker, fail, gated in cases:
            block = readme_block(marker)
            done, ran, _, _, _, _ = self.run_block(block, {("gcloud", "run"): serving, ("gcloud", "scheduler"): job})
            self.assertTrue(any(line.startswith(gated) for line in ran), (marker, ran, done.stderr))
            done, ran, _, _, _, _ = self.run_block(block, {}, fail)
            self.assertNotEqual(done.returncode, 0, (marker, ran))
            self.assertFalse(any(line.startswith(gated) for line in ran), (marker, ran))

    def test_the_tag_moves_only_once_the_job_is_off_it(self):
        # An interrupted probe leaves the job enabled on the handoff URL:
        # retagging would hand its next pass, with real keys, to a revision
        # nothing has checked.
        block = readme_block("--update-tags=handoff=")
        own = {"name": "q-wq-x", "state": "ENABLED",
               "httpTarget": {"uri": "https://q-wq-dsp", "oidcToken": {"audience": "https://q-wq-dsp"}}}
        on_tag = copy.deepcopy(own)
        on_tag["httpTarget"]["uri"] = "https://handoff---q-wq-dsp"
        paused = dict(copy.deepcopy(on_tag), state="PAUSED")
        for job, tagged in ((own, True), (on_tag, False), (paused, False)):
            done, ran, _, _, _, _ = self.run_block(block, {("gcloud", "scheduler"): job})
            self.assertEqual(any("--update-tags" in line for line in ran), tagged, (job, ran, done.stderr))
            if not tagged:
                self.assertIn("--uri=https://q-wq-dsp", done.stderr)

    def test_a_paused_queue_keeps_the_tag_until_its_job_is_restored(self):
        # A job paused while it calls the tag URL calls it again when its
        # owner resumes it, so the tag goes only once the job is back on the
        # dispatcher's own URL.
        block = readme_block("check_dispatcher_cutover.py restored")
        own = {"name": "q-wq-x", "state": "PAUSED",
               "httpTarget": {"uri": "https://q-wq-dsp", "oidcToken": {"audience": "https://q-wq-dsp"}}}
        on_tag = copy.deepcopy(own)
        on_tag["httpTarget"]["uri"] = "https://handoff---q-wq-dsp"
        for job, fail, removed in ((own, "", True), (on_tag, "", False), (own, "gcloud scheduler", False)):
            done, ran, checkout, scratch, _, _ = self.run_block(block, {("gcloud", "scheduler"): job}, fail)
            self.assertEqual(any("--remove-tags=handoff" in line for line in ran), removed, (job, fail, ran))
            self.assertEqual(done.returncode != 0, not removed, done.stderr)

    def test_the_probe_export_does_not_outlive_the_block(self):
        block = readme_block("probe --revision=")
        done, ran, checkout, scratch, _, _ = self.run_block(block, {("gcloud", "scheduler"): "{}"}, "gcloud scheduler")
        self.assertFalse(any(line.startswith("gcloud logging") for line in ran), ran)
        self.assertEqual((checkout, scratch), ([], []), ran)


class Detached(FreshRecord):
    """A forgotten entry's grant is live but in no state: later plans carry it
    in from the record the listing run wrote."""

    def run_guard(self, argv, plan):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            status = guard.main(argv, io.StringIO(json.dumps(inside(plan, argv))))
        return status, err.getvalue()

    def writers(self, *members):
        """The opt-in and an update of the queue's objectUser binding to
        members, from a prior state listing none."""
        plan = opt_in()
        after = {"bucket": "b/q-queue", "role": "roles/storage.objectUser", "members": list(members), "condition": []}
        plan["resource_changes"].append({
            "address": "google_storage_bucket_iam_binding.writers", "type": "google_storage_bucket_iam_binding",
            "mode": "managed", "change": {"actions": ["update"], "before": dict(after, members=[]),
                                          "after_unknown": {}, "after": after}})
        return plan

    def test_a_binding_dropping_a_forgotten_writer_stops_the_replan(self):
        # Step 4 forgot queue-writers["extra-0"]; the pinned dispatcher still
        # writes the queue through it, and this binding would drop it.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        status, err = self.run_guard(argv, self.writers(f"serviceAccount:{DEDICATED}"))
        self.assertEqual(status, 3, err)
        self.assertIn("google_storage_bucket_iam_binding.writers", err)
        self.assertNotIn("terraform state rm", err)

    def test_a_binding_keeping_a_forgotten_writer_passes(self):
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        status, err = self.run_guard(argv, self.writers(f"serviceAccount:{DEDICATED}", SHARED))
        self.assertEqual(status, 0, err)

    def deleted(self, kind, before, actions=("delete",), after=None):
        plan = opt_in()
        plan["resource_changes"].append({
            "address": f"{kind}.writers", "type": kind, "mode": "managed",
            "change": {"actions": list(actions), "before": before, "after": after, "after_unknown": {}}})
        return plan

    def test_replacing_a_binding_whose_stale_members_omit_a_forgotten_writer_stops_the_replan(self):
        # The replacement's create lists the shared account again, but its
        # delete removes the whole role under its condition first (or last),
        # and a create that fails leaves the pinned dispatcher cut off.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        before = {"bucket": "b/q-queue", "role": "roles/storage.objectUser", "members": [f"serviceAccount:{DEDICATED}"],
                  "condition": []}
        after = dict(before, members=[f"serviceAccount:{DEDICATED}", SHARED])
        for actions in (["delete", "create"], ["create", "delete"]):
            status, err = self.run_guard(argv, self.deleted("google_storage_bucket_iam_binding", before, actions, after))
            self.assertEqual(status, 3, (actions, err))
            self.assertIn("google_storage_bucket_iam_binding.writers", err)
            self.assertNotIn("terraform state rm", err)

    def test_deleting_a_binding_whose_stale_members_omit_a_forgotten_writer_stops_the_replan(self):
        # With -refresh=false the binding's prior members miss the live
        # forgotten writer, but the provider deletes the whole role under its
        # condition, cutting off the pinned dispatcher.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        before = {"bucket": "b/q-queue", "role": "roles/storage.objectUser", "members": [f"serviceAccount:{DEDICATED}"],
                  "condition": []}
        for actions in (["delete"], ["create", "delete"]):
            status, err = self.run_guard(argv, self.deleted("google_storage_bucket_iam_binding", before, actions))
            self.assertEqual(status, 3, (actions, err))
            self.assertIn("google_storage_bucket_iam_binding.writers", err)
            self.assertNotIn("terraform state rm", err)

    def test_deleting_a_policy_without_a_forgotten_writer_stops_the_replan(self):
        # Deleting a policy writes an empty one.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        before = {"bucket": "b/q-queue", "policy_data": json.dumps(
            {"bindings": [{"role": "roles/storage.objectViewer", "members": [f"serviceAccount:{DEDICATED}"]}]})}
        status, err = self.run_guard(argv, self.deleted("google_storage_bucket_iam_policy", before))
        self.assertEqual(status, 3, err)
        self.assertIn("google_storage_bucket_iam_policy.writers", err)

    def test_deleting_a_binding_for_another_role_or_bucket_is_refused(self):
        # The provider removes the role's live members, whatever the prior
        # state lists, and a group among them may be the account's only grant.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        for before in ({"bucket": "b/q-queue", "role": "roles/storage.objectViewer", "members": [], "condition": []},
                       {"bucket": "b/other", "role": "roles/storage.objectUser", "members": [], "condition": []}):
            status, err = self.run_guard(argv, self.deleted("google_storage_bucket_iam_binding", before))
            self.assertEqual(status, 3, (before, err))
            self.assertNotIn("terraform state rm", err)

    def dataset(self, before_access, after_access, actions=("update",), after_unknown=None):
        plan = opt_in()
        base = {"dataset_id": "events", "project": "p", "location": "US", "description": "d"}
        plan["resource_changes"].append({
            "address": "google_bigquery_dataset.events", "type": "google_bigquery_dataset", "mode": "managed",
            "change": {"actions": list(actions), "before": dict(base, access=before_access),
                       "after": dict(base, access=after_access), "after_unknown": after_unknown or {}}})
        return plan

    OTHER_READER = {"role": "READER", "user_by_email": "analyst@p.iam.gserviceaccount.com"}
    SHARED_READER = {"role": "READER", "user_by_email": ACCOUNT}

    def test_a_dataset_update_dropping_the_shared_reader_is_refused(self):
        # The dataset keeps another reader, so nothing is deleted, but the
        # provider writes the access list whole and the reconciler loses its
        # read grant.
        status, err = self.run_guard(ARGS, self.dataset([self.OTHER_READER, self.SHARED_READER], [self.OTHER_READER]))
        self.assertEqual(status, 3, err)
        self.assertIn("google_bigquery_dataset.events", err)
        self.assertIn("access list", err)
        self.assertNotIn("terraform state rm", err)

    def test_a_dataset_update_dropping_a_reader_named_by_iam_member_or_in_another_case_is_refused(self):
        for entry in ({"role": "READER", "iam_member": SHARED}, {"role": "READER", "user_by_email": ACCOUNT.upper()}):
            status, err = self.run_guard(ARGS, self.dataset([self.OTHER_READER, entry], [self.OTHER_READER]))
            self.assertEqual(status, 3, (entry, err))

    def test_a_dataset_access_list_dropping_a_grant_held_by_an_iam_member_is_refused(self):
        # dataset_iam_member adds its member to the same access list, which
        # the dataset's own write replaces.
        plan = self.dataset([self.OTHER_READER], [self.OTHER_READER, {"role": "WRITER", "user_by_email": "x@p.com"}])
        plan["resource_changes"].append(change(
            ["no-op"], {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer", "member": SHARED},
            {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer", "member": SHARED},
            address="google_bigquery_dataset_iam_member.reader"))
        status, err = self.run_guard(ARGS, plan)
        self.assertEqual(status, 3, err)
        self.assertIn("google_bigquery_dataset.events", err)

    def test_a_dataset_access_list_keeping_the_shared_reader_passes(self):
        # READER and dataViewer are one role, so a list that spells the kept
        # grant the other way still keeps it.
        plan = self.dataset([self.OTHER_READER, self.SHARED_READER],
                            [{"role": "roles/bigquery.dataViewer", "user_by_email": ACCOUNT}])
        plan["resource_changes"].append(change(
            ["no-op"], {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer", "member": SHARED},
            {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer", "member": SHARED},
            address="google_bigquery_dataset_iam_member.reader"))
        status, err = self.run_guard(ARGS, plan)
        self.assertEqual(status, 0, err)

    GROUP_READER = {"role": "READER", "group_by_email": "reconcilers@p.com"}

    def test_a_dataset_update_dropping_a_group_reader_is_refused(self):
        # The shared account may read the dataset only through the group, and
        # the plan can't show it: removing the entry, with another reader
        # kept, may cut the reconciler off.
        status, err = self.run_guard(ARGS, self.dataset([self.OTHER_READER, self.GROUP_READER], [self.OTHER_READER]))
        self.assertEqual(status, 3, err)
        self.assertIn("google_bigquery_dataset.events", err)
        self.assertIn("group", err)
        self.assertNotIn("terraform state rm", err)

    def test_a_dataset_update_narrowing_or_dropping_an_indirect_entry_is_refused(self):
        for before, after in (
                ([dict(self.GROUP_READER, role="WRITER")], [self.GROUP_READER]),
                ([{"role": "READER", "domain": "p.com"}], []),
                ([{"role": "READER", "special_group": "projectReaders"}], []),
                ([{"role": "READER", "iam_member": "principalSet://goog/group/x"}], [])):
            status, err = self.run_guard(ARGS, self.dataset([self.OTHER_READER, *before], [self.OTHER_READER, *after]))
            self.assertEqual(status, 3, (before, err))

    def test_deleting_a_dataset_with_a_group_reader_is_refused(self):
        plan = self.dataset([self.GROUP_READER], None, actions=("delete",))
        plan["resource_changes"][-1]["change"]["after"] = None
        status, err = self.run_guard(ARGS, plan)
        self.assertEqual(status, 3, err)

    def test_deleting_a_dataset_binding_whose_member_is_a_group_is_refused(self):
        # The shared account reads the dataset only through the group; the
        # provider deletes the role binding and patches the access list, with
        # the detached dispatcher grants otherwise kept.
        before = {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer",
                  "members": ["group:reconcilers@p.com"], "condition": []}
        for argv in (ARGS, [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]):
            plan = self.deleted("google_bigquery_dataset_iam_binding", before)
            plan["resource_changes"][-1]["address"] = "google_bigquery_dataset_iam_binding.readers"
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, 3, err)
            self.assertIn("google_bigquery_dataset_iam_binding.readers", err)
            self.assertIn("group", err)
            self.assertNotIn("terraform state rm", err)

    def test_creating_a_dataset_binding_on_an_existing_dataset_is_refused(self):
        # The shared account reads the dataset only through a group in its
        # live access list, which the plan never shows; creating a dataViewer
        # binding for another reader replaces that role's live members.
        after = {"dataset_id": "events", "project": "p", "role": "roles/bigquery.dataViewer",
                 "members": ["user:analyst@p.com"], "condition": []}
        for argv in (ARGS, [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]):
            plan = self.deleted("google_bigquery_dataset_iam_binding", None, ["create"], after)
            plan["resource_changes"][-1]["address"] = "google_bigquery_dataset_iam_binding.readers"
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, 3, err)
            self.assertIn("google_bigquery_dataset_iam_binding.readers", err)
            self.assertNotIn("terraform state rm", err)

    def test_a_new_binding_beside_a_group_grant_for_its_role_stops_the_replan(self):
        # The shared account holds the role only through a group, which a
        # no-op member grant at another address records. A new binding for
        # that role naming only an unrelated member replaces the role's live
        # members and drops the group with it.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        group = {"bucket": "b/other", "role": "roles/storage.legacyBucketReader", "member": "group:dispatchers@p.com",
                 "condition": []}
        plan = self.deleted("google_storage_bucket_iam_binding", None, ["create"],
                            {"bucket": "b/other", "role": "roles/storage.legacyBucketReader", "condition": [],
                             "members": ["user:analyst@p.com"]})
        plan["resource_changes"].append({
            "address": "google_storage_bucket_iam_member.dispatchers", "type": "google_storage_bucket_iam_member",
            "mode": "managed", "change": {"actions": ["no-op"], "before": group, "after": group, "after_unknown": {}}})
        status, err = self.run_guard(argv, plan)
        self.assertEqual(status, 3, err)
        self.assertIn("google_storage_bucket_iam_binding.writers", err)
        self.assertNotIn("terraform state rm", err)

    def test_authoritative_writes_on_existing_resources_are_refused(self):
        # A policy created on an existing project, a binding replaced, and an
        # update that narrows a binding's members.
        binding = {"bucket": "b/other", "role": "roles/storage.objectViewer", "condition": [],
                   "members": ["user:a@p.com", "user:b@p.com"]}
        for kind, before, actions, after in (
                ("google_project_iam_policy", None, ["create"],
                 {"project": "p", "policy_data": json.dumps({"bindings": [{"role": "roles/viewer",
                                                                           "members": ["user:a@p.com"]}]})}),
                ("google_storage_bucket_iam_binding", binding, ["delete", "create"], binding),
                ("google_storage_bucket_iam_binding", binding, ["update"], dict(binding, members=["user:a@p.com"]))):
            status, err = self.run_guard(ARGS, self.deleted(kind, before, actions, after))
            self.assertEqual(status, 3, (kind, actions, err))
            self.assertNotIn("terraform state rm", err)

    def test_a_binding_on_a_bucket_unknown_at_plan_is_refused(self):
        # The binding takes its bucket from terraform_data.bucket.output, whose
        # input is an existing bucket's name: unknown at plan, with no bucket
        # created. The shared account holds the role only through a group
        # that a no-op member grant records; at apply the output resolves to
        # that bucket and the binding replaces the role's members.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        group = {"bucket": "b/other", "role": "roles/storage.legacyBucketReader", "member": "group:dispatchers@p.com",
                 "condition": []}
        for args in (ARGS, argv):
            plan = self.deleted("google_storage_bucket_iam_binding", None, ["create"],
                                {"role": "roles/storage.legacyBucketReader", "condition": [],
                                 "members": ["user:analyst@p.com"]})
            plan["resource_changes"][-1]["change"]["after_unknown"] = {"bucket": True}
            plan["resource_changes"] += [
                {"address": "terraform_data.bucket", "type": "terraform_data", "mode": "managed",
                 "change": {"actions": ["create"], "before": None, "after": {"input": "b/other"},
                            "after_unknown": {"id": True, "output": True}}},
                {"address": "google_storage_bucket_iam_member.dispatchers", "type": "google_storage_bucket_iam_member",
                 "mode": "managed",
                 "change": {"actions": ["no-op"], "before": group, "after": group, "after_unknown": {}}}]
            status, err = self.run_guard(args, plan)
            self.assertEqual(status, 3, err)
            self.assertIn("google_storage_bucket_iam_binding.writers", err)
            self.assertNotIn("terraform state rm", err)

    def test_iam_writes_dropping_an_indirect_member_are_refused(self):
        # A binding narrowed to drop a group, a member resource deleted, a
        # policy losing a principal set, and a single access entry deleted,
        # on any resource.
        binding = {"bucket": "b/other", "role": "roles/storage.objectViewer", "condition": [],
                   "members": ["group:g@p.com", "user:a@p.com"]}
        cases = (
            ("google_storage_bucket_iam_binding", binding, ["update"], dict(binding, members=["user:a@p.com"])),
            ("google_project_iam_member", {"project": "p", "role": "roles/viewer", "member": "domain:p.com",
                                           "condition": []}, ["delete"], None),
            ("google_project_iam_policy", {"project": "p", "policy_data": json.dumps({"bindings": [
                {"role": "roles/viewer", "members": ["principalSet://goog/group/x", "user:a@p.com"]}]})},
             ["update"], {"project": "p", "policy_data": json.dumps({"bindings": [
                 {"role": "roles/viewer", "members": ["user:a@p.com"]}]})}),
            ("google_bigquery_dataset_access", {"dataset_id": "events", "project": "p", "role": "READER",
                                                "group_by_email": "g@p.com"}, ["delete"], None),
        )
        for kind, before, actions, after in cases:
            status, err = self.run_guard(ARGS, self.deleted(kind, before, actions, after))
            self.assertEqual(status, 3, (kind, err))
            self.assertNotIn("terraform state rm", err)

    def test_iam_writes_keeping_or_adding_indirect_members_pass(self):
        binding = {"bucket": "b/other", "role": "roles/storage.objectViewer", "condition": [],
                   "members": ["group:g@p.com"]}
        for kind, before, actions, after in (
                ("google_storage_bucket_iam_binding", binding, ["update"],
                 dict(binding, members=["group:g@p.com", "user:a@p.com"])),
                ("google_project_iam_member", {"project": "p", "role": "roles/viewer", "member": "user:a@p.com",
                                               "condition": []}, ["delete"], None)):
            status, err = self.run_guard(ARGS, self.deleted(kind, before, actions, after))
            self.assertEqual(status, 0, (kind, err))

    def test_a_dataset_update_keeping_its_group_reader_passes(self):
        status, err = self.run_guard(ARGS, self.dataset([self.GROUP_READER, self.OTHER_READER], [self.GROUP_READER]))
        self.assertEqual(status, 0, err)

    def test_a_dataset_update_leaving_its_access_list_passes(self):
        access = [self.OTHER_READER, self.SHARED_READER]
        status, err = self.run_guard(ARGS, self.dataset(access, access))
        self.assertEqual(status, 0, err)

    def test_a_dataset_access_list_unknown_at_plan_is_refused(self):
        status, err = self.run_guard(ARGS, self.dataset([self.SHARED_READER], None, after_unknown={"access": True}))
        self.assertEqual(status, 3, err)

    def test_removing_the_shared_dataset_access_entry_is_refused(self):
        plan = opt_in()
        plan["resource_changes"].append(change(
            ["delete"], {"dataset_id": "events", "project": "p", "role": "READER", "user_by_email": ACCOUNT}, None,
            address="google_bigquery_dataset_access.shared"))
        status, err = self.run_guard(ARGS, plan)
        self.assertEqual(status, 3, err)
        self.assertIn("google_bigquery_dataset_access.shared", err)

    def test_a_replan_without_the_record_is_refused(self):
        status, err = self.run_guard(ARGS[:2], opt_in())
        self.assertEqual(status, 4, err)
        self.assertIn("--detached", err)
        self.assertEqual(self.run_guard(ARGS[:2], self.writers(f"serviceAccount:{DEDICATED}"))[0], 4)

    def test_the_listing_run_records_what_the_replan_checks(self):
        path = os.path.join(TMP, "recorded.json")
        plan = opt_in()
        plan["resource_changes"].append(change(
            ["delete"], {"bucket": "b/q-queue", "role": "roles/storage.objectUser", "member": SHARED}, None,
            address=f'{MODULE}.google_storage_bucket_iam_member.queue-writers["extra-0"]'))
        plan["resource_changes"].append(change(
            ["delete"], {"name": "projects/p/locations/us-central1/services/target", "location": "us-central1", "role": "roles/run.invoker", "member": SHARED},
            None, address=first_run(f"{MODULE}.")[1]))
        status, err = self.run_guard([*ARGS[:2], f"--record={path}"], plan)
        self.assertEqual(status, 1, err)
        self.assertIn(f"--detached={path}", err)
        with open(path) as f:
            self.assertIn(QUEUE_WRITER, json.load(f)["grants"])
        argv = [*ARGS[:2], f"--detached={path}"]
        self.assertEqual(self.run_guard(argv, self.writers(f"serviceAccount:{DEDICATED}"))[0], 3)
        self.assertEqual(self.run_guard(argv, opt_in())[0], 0)

    def test_a_fresh_record_after_a_partial_forget_is_refused(self):
        # Step 4 forgot the queue writer and was interrupted. A retry with a
        # new --record and no --detached would write a record without it.
        for kept in first_run(f"{MODULE}."):
            path = os.path.join(TMP, "retry.json")
            if os.path.exists(path):
                os.remove(path)
            status, err = self.run_guard([*ARGS[:2], f"--record={path}"], deleted(HANDOFF[0], kept))
            self.assertEqual(status, 2, (kept, err))
            self.assertIn("--detached=FILE", err)
            self.assertNotIn("terraform state rm", err)
            self.assertFalse(os.path.exists(path), kept)
        status, err = self.run_guard([*ARGS[:2], f"--record={path}"], deleted(HANDOFF[0], *first_run(f"{MODULE}.")))
        self.assertEqual(status, 1, err)

    def test_the_first_run_entries_are_forgotten_first(self):
        # State holds one queue-writer entry. Forgotten first, it makes every
        # interrupted forget one the retry's first-run check refuses without
        # the record; an error-broker entry forgotten alone would go unnoticed.
        state = [a for a in HANDOFF if not a.endswith("queue-writers[2]")] + [
            f'{MODULE}.module.dispatcher-calls-target["us-east4"].google_cloud_run_v2_service_iam_member.authorize-calls']
        path = os.path.join(TMP, "ordered.json")
        if os.path.exists(path):
            os.remove(path)
        status, err = self.run_guard([*ARGS[:2], f"--record={path}"], deleted(*reversed(state)))
        self.assertEqual(status, 1, err)
        forgotten = [shlex.split(line)[3] for line in err.splitlines() if line.strip().startswith("terraform state rm")]
        self.assertEqual(sorted(forgotten), sorted(state))
        self.assertTrue(forgotten[0].endswith('queue-writers["extra-0"]'), forgotten)
        self.assertTrue(all("dispatcher-calls-target" in a for a in forgotten[1:3]), forgotten)
        # Interrupted after any prefix of that order, a retry with a fresh
        # record and no --detached is refused.
        for n in range(1, len(forgotten)):
            retry = os.path.join(TMP, "ordered-retry.json")
            if os.path.exists(retry):
                os.remove(retry)
            status, err = self.run_guard([*ARGS[:2], f"--record={retry}"], deleted(*forgotten[n:]))
            self.assertEqual(status, 2, (forgotten[:n], err))
            self.assertFalse(os.path.exists(retry))

    def test_a_first_run_with_two_queue_writers_is_refused(self):
        # Forgetting one and losing the record would leave a retry that looks
        # like a first run, so the first run itself is refused.
        path = os.path.join(TMP, "two-writers.json")
        if os.path.exists(path):
            os.remove(path)
        writers = [f'{MODULE}.google_storage_bucket_iam_member.queue-writers["extra-0"]',
                   f'{MODULE}.google_storage_bucket_iam_member.queue-writers["extra-1"]']
        status, err = self.run_guard([*ARGS[:2], f"--record={path}"], deleted(*writers, *first_run(f"{MODULE}.")[1:]))
        self.assertEqual(status, 2, err)
        self.assertIn("2 queue-bucket writer entries", err)
        self.assertNotIn("terraform state rm", err)
        self.assertFalse(os.path.exists(path))

    def test_a_replaced_or_deleted_queue_bucket_is_refused(self):
        # The detached writer has no IAM address left in the plan, but
        # deleting the bucket deletes its grant and the queued objects.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        address = f"{MODULE}.google_storage_bucket.global-workqueue[0]"
        for actions in (["delete", "create"], ["create", "delete"], ["delete"]):
            plan = opt_in()
            plan["resource_changes"].append({
                "address": address, "type": "google_storage_bucket", "mode": "managed",
                "change": {"actions": actions, "before": {"name": "q-queue", "project": "p", "location": "US"},
                           "after": None if actions == ["delete"] else {"name": "q-queue", "project": "p"},
                           "after_unknown": {}}})
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, 3, (actions, err))
            self.assertIn(address, err)
        # An in-place update, or deleting another bucket, keeps the grant.
        for actions, name in ((["update"], "q-queue"), (["delete"], "other")):
            plan = opt_in()
            plan["resource_changes"].append({
                "address": address, "type": "google_storage_bucket", "mode": "managed",
                "change": {"actions": actions, "before": {"name": name, "project": "p"},
                           "after": None if actions == ["delete"] else {"name": name, "project": "p"},
                           "after_unknown": {}}})
            self.assertEqual(self.run_guard(argv, plan)[0], 0, (actions, name))

    def test_a_replaced_subscription_under_an_unchanged_grant_is_refused(self):
        # The reader entry names the subscription by literal name, so it
        # plans no change while the subscription, its messages and its
        # grant are deleted under it.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        reader = {"subscription": "q-sub", "project": "p", "role": "roles/pubsub.subscriber",
                  "member": f"serviceAccount:{ACCOUNT}", "condition": []}
        address = "google_pubsub_subscription.queue"
        for actions, name in ((["delete", "create"], "q-sub"), (["create", "delete"], "projects/p/subscriptions/q-sub"),
                              (["delete"], "q-sub"), (["update"], "q-sub"), (["delete"], "other")):
            plan = opt_in()
            plan["resource_changes"] += [
                {"address": "google_pubsub_subscription_iam_member.reader", "type": "google_pubsub_subscription_iam_member",
                 "mode": "managed", "change": {"actions": ["no-op"], "before": reader, "after": reader, "after_unknown": {}}},
                {"address": address, "type": "google_pubsub_subscription", "mode": "managed",
                 "change": {"actions": actions, "before": {"name": name, "project": "p"},
                            "after": None if actions == ["delete"] else {"name": name, "project": "p"},
                            "after_unknown": {}}}]
            status, err = self.run_guard(argv, plan)
            if actions == ["update"] or name == "other":
                self.assertEqual(status, 0, (actions, name, err))
            else:
                self.assertEqual(status, 3, (actions, name, err))
                self.assertIn(address, err)

    def test_a_deleted_parent_of_an_unchanged_grant_is_refused(self):
        # Deleting a dataset with delete_contents_on_destroy deletes its
        # tables, and a table grant named by literal IDs plans no change.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        grant = {"dataset_id": "d", "table_id": "t", "project": "p", "role": "roles/bigquery.dataViewer",
                 "member": f"serviceAccount:{ACCOUNT}", "condition": []}
        cases = (
            ("google_bigquery_dataset.events", "google_bigquery_dataset",
             {"dataset_id": "d", "project": "p", "delete_contents_on_destroy": True}, 3),
            ("google_bigquery_dataset.events", "google_bigquery_dataset", {"dataset_id": "d"}, 3),
            ("google_bigquery_table.events", "google_bigquery_table", {"dataset_id": "d", "table_id": "t", "project": "p"}, 3),
            ("google_bigquery_dataset.events", "google_bigquery_dataset", {"dataset_id": "other", "project": "p"}, 0),
            ("google_bigquery_table.events", "google_bigquery_table", {"dataset_id": "d", "table_id": "u", "project": "p"}, 0),
        )
        for address, kind, before, want in cases:
            for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
                plan = opt_in()
                plan["resource_changes"] += [
                    {"address": "google_bigquery_table_iam_member.reader", "type": "google_bigquery_table_iam_member",
                     "mode": "managed", "change": {"actions": ["no-op"], "before": grant, "after": grant,
                                                   "after_unknown": {}}},
                    {"address": address, "type": kind, "mode": "managed",
                     "change": {"actions": actions, "before": before,
                                "after": None if actions == ["delete"] else before, "after_unknown": {}}}]
                status, err = self.run_guard(argv, plan)
                self.assertEqual(status, want, (before, actions, err))
                if want:
                    self.assertIn(address, err)

    def test_a_deleted_or_disabled_custom_role_is_refused(self):
        # The telemetry member keeps the role's name and plans no change;
        # IAM stops honouring it once the role is deleted or disabled.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        member = {"project": "p", "role": "projects/p/roles/telemetry", "member": f"serviceAccount:{ACCOUNT}",
                  "condition": []}
        role = {"role_id": "telemetry", "project": "p", "stage": "GA", "deleted": False,
                "permissions": ["monitoring.timeSeries.create", "cloudtrace.traces.patch"]}
        cases = (
            (["delete"], None, {}, 3),
            (["delete", "create"], role, {}, 3),
            (["update"], dict(role, stage="DISABLED"), {}, 3),
            (["update"], dict(role, permissions=["cloudtrace.traces.patch"]), {}, 3),
            (["update"], role, {"permissions": True}, 3),
            (["update"], dict(role, title="Telemetry"), {}, 0),
            (["update"], dict(role, permissions=role["permissions"] + ["logging.logEntries.create"]), {}, 0),
        )
        for actions, after, unknown, want in cases:
            plan = opt_in()
            plan["resource_changes"] += [
                {"address": "google_project_iam_member.telemetry", "type": "google_project_iam_member",
                 "mode": "managed", "change": {"actions": ["no-op"], "before": member, "after": member,
                                               "after_unknown": {}}},
                {"address": "google_project_iam_custom_role.telemetry", "type": "google_project_iam_custom_role",
                 "mode": "managed", "change": {"actions": actions, "before": role, "after": after,
                                               "after_unknown": unknown}}]
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, want, (actions, after, unknown, err))
            if want:
                self.assertIn("google_project_iam_custom_role.telemetry", err)

    def test_a_new_or_changed_deny_policy_is_refused(self):
        # The detached writer's allow grant stays, and IAM enforces the deny
        # over it as soon as the policy takes effect.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        deny = {"parent": "cloudresourcemanager.googleapis.com%2Fprojects%2Fp", "name": "queue-deny",
                "rules": [{"deny_rule": [{"denied_principals": [f"principal://iam.googleapis.com/projects/-/serviceAccounts/{ACCOUNT}"],
                                          "denied_permissions": ["storage.googleapis.com/objects.get"]}]}]}
        cases = (
            ("google_iam_deny_policy", ["create"], None, deny, 3),
            ("google_iam_deny_policy", ["update"], dict(deny, rules=[]), deny, 3),
            ("google_iam_deny_policy", ["delete", "create"], deny, deny, 3),
            ("google_iam_principal_access_boundary_policy", ["create"], None, {"principal_access_boundary_policy_id": "b"}, 3),
            ("google_iam_projects_policy_binding", ["create"], None, {"policy_binding_id": "b"}, 3),
            ("google_iam_deny_policy", ["delete"], deny, None, 0),
            ("google_iam_deny_policy", ["no-op"], deny, deny, 0),
            # Eligibility is the union of the boundaries bound to the account,
            # so dropping the one that covers the queue's project narrows it.
            ("google_iam_projects_policy_binding", ["delete"], {"policy_binding_id": "b"}, None, 3),
            ("google_iam_folders_policy_binding", ["delete"], {"policy_binding_id": "b"}, None, 3),
            ("google_iam_organizations_policy_binding", ["delete"], {"policy_binding_id": "b"}, None, 3),
            ("google_iam_principal_access_boundary_policy", ["delete"],
             {"principal_access_boundary_policy_id": "b"}, None, 3),
            ("google_iam_projects_policy_binding", ["no-op"], {"policy_binding_id": "b"},
             {"policy_binding_id": "b"}, 0),
        )
        for kind, actions, before, after, want in cases:
            plan = opt_in()
            plan["resource_changes"].append({
                "address": f"{kind}.queue", "type": kind, "mode": "managed",
                "change": {"actions": actions, "before": before, "after": after, "after_unknown": {}}})
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, want, (kind, actions, err))
            if want:
                self.assertIn(f"{kind}.queue", err)

    def test_a_group_membership_narrowed_during_the_handoff_is_refused(self):
        # The shared account reads secrets only through a group, whose project
        # grant plans no change. Giving its membership an expiry updates it in
        # place, the grant stays listed, and the old revision loses the secret
        # when the membership expires.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        grant = {"project": "p", "role": "roles/secretmanager.secretAccessor",
                 "member": "group:dispatchers@p.com", "condition": []}
        member = {"group": "groups/dispatchers", "preferred_member_key": [{"id": ACCOUNT, "namespace": ""}],
                  "roles": [{"name": "MEMBER", "expiry_detail": []}]}
        expiring = dict(member, roles=[{"name": "MEMBER",
                                        "expiry_detail": [{"expire_time": "2026-12-18T00:00:00Z"}]}])
        group = {"group_key": [{"id": "dispatchers@p.com", "namespace": ""}], "parent": "customers/c"}
        cases = (
            ("google_cloud_identity_group_membership", ["update"], member, expiring, {}, 3),
            ("google_cloud_identity_group_membership", ["update"], member, member, {"roles": True}, 3),
            ("google_cloud_identity_group_membership", ["delete"], member, None, {}, 3),
            ("google_cloud_identity_group_membership", ["delete", "create"], member, member, {}, 3),
            ("google_cloud_identity_group", ["delete"], group, None, {}, 3),
            ("google_cloud_identity_group_membership", ["create"], None, member, {}, 0),
            ("google_cloud_identity_group_membership", ["no-op"], member, member, {}, 0),
        )
        for args in (ARGS, argv):
            for kind, actions, before, after, unknown, want in cases:
                plan = opt_in()
                plan["resource_changes"] += [
                    {"address": "google_project_iam_member.dispatchers", "type": "google_project_iam_member",
                     "mode": "managed", "change": {"actions": ["no-op"], "before": grant, "after": grant,
                                                   "after_unknown": {}}},
                    {"address": f"{kind}.dispatchers", "type": kind, "mode": "managed",
                     "change": {"actions": actions, "before": before, "after": after, "after_unknown": unknown}}]
                status, err = self.run_guard(args, plan)
                self.assertEqual(status, want, (args, kind, actions, unknown, err))
                if want:
                    self.assertIn(f"{kind}.dispatchers", err)
                    self.assertNotIn("terraform state rm", err)

    def test_a_write_outside_the_module_is_refused(self):
        # The provider disables the project's default accounts when it
        # creates this resource; the shared account's grants plan no change,
        # and nothing in the plan names it. Any root write is refused; a
        # no-op, a read or a forget there changes nothing in the cloud.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        grant = {"project": "p", "role": "roles/secretmanager.secretAccessor",
                 "member": f"serviceAccount:{ACCOUNT}", "condition": []}
        defaults = {"project": "p", "action": "DISABLE", "restore_policy": "REVERT"}
        cases = (
            ("google_project_default_service_accounts.this", ["create"], None, defaults, 3),
            ("google_project_default_service_accounts.this", ["update"], dict(defaults, action="DEPRIVILEGE"),
             defaults, 3),
            ("google_storage_bucket.logs", ["create"], None, {"name": "logs"}, 3),
            ("module.other.google_pubsub_topic.t", ["delete"], {"name": "t"}, None, 3),
            # A module whose name starts with the queue's is another module.
            (f"{MODULE}-two.google_pubsub_topic.t", ["create"], None, {"name": "t"}, 3),
            ("google_storage_bucket.logs", ["no-op"], {"name": "logs"}, {"name": "logs"}, 0),
            ("data.google_project.this", ["read"], None, {"project_id": "p"}, 0),
            # An action list that says nothing can hide any write.
            ("google_storage_bucket.logs", [], None, {"name": "logs"}, 3),
            ("google_storage_bucket.logs", None, None, {"name": "logs"}, 3),
        )
        for args in (ARGS, argv):
            for address, actions, before, after, want in cases:
                plan = opt_in()
                plan["resource_changes"] += [
                    {"address": "google_project_iam_member.secrets", "type": "google_project_iam_member",
                     "mode": "managed", "change": {"actions": ["no-op"], "before": grant, "after": grant,
                                                   "after_unknown": {}}},
                    {"address": address, "mode": "data" if address.startswith("data.") else "managed",
                     "change": {"actions": actions, "before": before, "after": after, "after_unknown": {}}}]
                with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
                    status = guard.main(args, io.StringIO(json.dumps(plan)))
                self.assertEqual(status, want, (args, address, actions, err.getvalue()))
                if want:
                    self.assertIn(f"writes {address}, outside {MODULE}", err.getvalue())
                    self.assertNotIn("terraform state rm", err.getvalue())

    def test_a_root_write_beside_the_module_as_root_is_refused(self):
        # With --module=. the root is the queue's module, but it can declare
        # more beside it: disabling the project's default accounts there
        # stops the handoff before it lists entries to forget or says to apply.
        path = os.path.join(TMP, "root-detached.json")
        grant = {"project": "p", "role": "roles/secretmanager.secretAccessor",
                 "member": f"serviceAccount:{ACCOUNT}", "condition": []}
        defaults = {"project": "p", "action": "DISABLE", "restore_policy": "REVERT"}
        extra = [
            {"address": "google_project_iam_member.secrets", "type": "google_project_iam_member", "mode": "managed",
             "change": {"actions": ["no-op"], "before": grant, "after": grant, "after_unknown": {}}},
            {"address": "google_project_default_service_accounts.this", "mode": "managed",
             "type": "google_project_default_service_accounts",
             "change": {"actions": ["create"], "before": None, "after": defaults, "after_unknown": {}}},
        ]
        for revoked in ([], first_run("")):
            for writes, want in ((extra, 3), (extra[:1], 1 if revoked else 0)):
                record(QUEUE_WRITER, module=".", name="root-detached.json")
                plan = deleted(*revoked, module=".")
                plan["resource_changes"] += copy.deepcopy(writes)
                argv = [f"--account={ACCOUNT}", "--module=.", f"--detached={path}", f"--record={path}"]
                with contextlib.redirect_stderr(io.StringIO()) as err, \
                        contextlib.redirect_stdout(io.StringIO()) as out:
                    status = guard.main(argv, io.StringIO(json.dumps(plan)))
                self.assertEqual(status, want, (revoked, len(writes), err.getvalue()))
                if want == 3:
                    said = err.getvalue() + out.getvalue()
                    self.assertIn("writes google_project_default_service_accounts.this, outside this module's "
                                  "own resources", said)
                    self.assertNotIn("terraform state rm", said)
                    self.assertNotIn("terraform apply", said)

    def test_the_module_as_root_owns_only_what_it_declares(self):
        # ROOT_OWN names this module's resources and module calls; a new one
        # left out of it would read as a write outside the module.
        here = os.path.dirname(os.path.abspath(guard.__file__))
        declared = set()
        for name in os.listdir(here):
            if name.endswith(".tf"):
                with open(os.path.join(here, name)) as f:
                    text = f.read()
                declared |= {f"{t}.{n}" for t, n in re.findall(r'^resource "([^"]+)" "([^"]+)"', text, re.M)}
                declared |= {f"module.{n}" for n in re.findall(r'^module "([^"]+)"', text, re.M)}
        self.assertEqual(set(guard.ROOT_OWN), declared)
        for address, want in (
                ('module.dispatcher-service[0].module.this.google_cloud_run_v2_service.this["r"]', True),
                ('google_storage_bucket_iam_member.queue-writers["extra-0"]', True),
                ("random_string.dispatcher[0]", True),
                ("google_storage_bucket.logs", False),
                ("module.dispatcher-service-two.google_pubsub_topic.t", False),
                ("module.other.module.reconciler.google_pubsub_topic.t", False),
                ("google_project_default_service_accounts.this", False)):
            self.assertEqual(guard.root_owned(address), want, address)

    def test_a_policy_whose_keys_differ_only_in_case_is_refused(self):
        # The provider decodes policy_data ignoring case and keeps the last
        # match, so it writes the second list, which drops the detached writer.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        kept = '{"role": "roles/storage.objectUser", "members": ["%s"]}' % SHARED
        dropped = '{"role": "roles/storage.objectUser", "members": ["serviceAccount:%s"]}' % DEDICATED
        cases = (
            ('{"bindings": [%s], "Bindings": [%s]}' % (kept, dropped), 3),
            ('{"bindings": [%s], "bindings": [%s]}' % (kept, dropped), 3),
            ('{"bindings": [%s], "BINDINGS": []}' % kept, 3),
            ('{"bindings": [{"role": "roles/storage.objectUser", "members": ["%s"], "Members": []}]}' % SHARED, 3),
            ('{"Bindings": [%s]}' % kept, 3),
            ('{"bindings": [%s]}' % kept, 0),
        )
        for policy, want in cases:
            plan = opt_in()
            plan["resource_changes"].append({
                "address": "google_storage_bucket_iam_policy.queue", "type": "google_storage_bucket_iam_policy",
                "mode": "managed", "change": {"actions": ["update"],
                                              "before": {"bucket": "q-queue", "policy_data": '{"bindings": []}'},
                                              "after": {"bucket": "q-queue", "policy_data": policy},
                                              "after_unknown": {}}})
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, want, (policy, err))
            if want:
                self.assertIn("google_storage_bucket_iam_policy.queue", err)

    def test_disabling_the_shared_account_is_refused(self):
        # The reconciler keeps its email and every IAM entry plans no-op,
        # while the traffic pin still sends the old revision's work through it.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        sa = {"account_id": "shared", "email": ACCOUNT, "project": "p", "disabled": False}
        cases = (
            (["update"], dict(sa, disabled=True), {}, 3),
            (["update"], sa, {"disabled": True}, 3),
            (["delete"], None, {}, 3),
            (["update"], dict(sa, display_name="shared"), {}, 0),
            (["update"], dict(sa, email="other@p.iam.gserviceaccount.com", disabled=True), {}, 3),
        )
        for actions, after, unknown, want in cases:
            plan = opt_in()
            plan["resource_changes"].append({
                "address": "google_service_account.shared", "type": "google_service_account", "mode": "managed",
                "change": {"actions": actions, "before": sa, "after": after, "after_unknown": unknown}})
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, want, (actions, after, unknown, err))
        other = {"account_id": "other", "email": "other@p.iam.gserviceaccount.com", "project": "p", "disabled": False}
        plan = opt_in()
        plan["resource_changes"].append({
            "address": "google_service_account.other", "type": "google_service_account", "mode": "managed",
            "change": {"actions": ["update"], "before": other, "after": dict(other, disabled=True), "after_unknown": {}}})
        self.assertEqual(self.run_guard(argv, plan)[0], 0)

    def test_a_deleted_resource_of_an_unmapped_type_is_refused(self):
        # Nothing maps its fields to an IAM scope, so it may hold a grant.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        address = "google_spanner_database.queue"
        for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
            plan = opt_in()
            plan["resource_changes"].append({
                "address": address, "type": "google_spanner_database", "mode": "managed",
                "change": {"actions": actions, "before": {"name": "db", "instance": "i", "project": "p"},
                           "after": None if actions == ["delete"] else {"name": "db", "instance": "i", "project": "p"},
                           "after_unknown": {}}})
            status, err = self.run_guard(argv, plan)
            self.assertEqual(status, 3, (actions, err))
            self.assertIn(address, err)

    def test_a_deleted_project_or_service_is_refused(self):
        # The queue keeps its project ID through another input, so its own
        # entries plan nothing while their parent project or API goes.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        cases = (
            ("google_project.queue", "google_project", {"project_id": "p", "deletion_policy": "DELETE"}),
            ("google_project.queue", "google_project", {"project_id": "p"}),
            ("google_project_service.run", "google_project_service",
             {"project": "p", "service": "run.googleapis.com", "disable_on_destroy": True}),
        )
        for address, kind, before in cases:
            for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
                plan = opt_in()
                plan["resource_changes"].append({
                    "address": address, "type": kind, "mode": "managed",
                    "change": {"actions": actions, "before": before,
                               "after": None if actions == ["delete"] else before, "after_unknown": {}}})
                status, err = self.run_guard(argv, plan)
                self.assertEqual(status, 3, (address, before, actions, err))
                self.assertIn(address, err)
        # An abandoned project and a service left enabled keep what they hold.
        for address, kind, before in (
            ("google_project.queue", "google_project", {"project_id": "p", "deletion_policy": "ABANDON"}),
            ("google_project_service.run", "google_project_service",
             {"project": "p", "service": "run.googleapis.com", "disable_on_destroy": False}),
        ):
            plan = opt_in()
            plan["resource_changes"].append({
                "address": address, "type": kind, "mode": "managed",
                "change": {"actions": ["delete"], "before": before, "after": None, "after_unknown": {}}})
            self.assertEqual(self.run_guard(argv, plan)[0], 0, (address, before))

    def moved(self, kind, before, after, actions=("update",), unknown=None):
        """The opt-in, a no-op folder grant of the shared account's secret
        access, and a change to kind from before to after."""
        plan = opt_in()
        grant = {"folder": "folders/111", "role": "roles/secretmanager.secretAccessor", "member": SHARED,
                 "condition": []}
        plan["resource_changes"] += [
            {"address": "google_folder_iam_member.secrets", "type": "google_folder_iam_member", "mode": "managed",
             "change": {"actions": ["no-op"], "before": grant, "after": grant, "after_unknown": {}}},
            {"address": f"{kind}.queue", "type": kind, "mode": "managed",
             "change": {"actions": list(actions), "before": before, "after": after,
                        "after_unknown": unknown or {}}},
        ]
        return plan

    def test_moving_the_project_out_from_under_a_folder_grant_stops_the_replan(self):
        # The reconciler reads a secret in the project through the folder's
        # grant. Moving the project to a sibling folder deletes nothing and
        # leaves the grant at no-op, but IAM stops inheriting it.
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        before = {"project_id": "p", "folder_id": "111", "org_id": None, "deletion_policy": "PREVENT"}
        status, err = self.run_guard(argv, self.moved("google_project", before, dict(before, folder_id="222")))
        self.assertEqual(status, 3, err)
        self.assertIn(f"moves {MODULE}.google_project.queue to another parent", err)
        self.assertNotIn("terraform state rm", err)

    def test_any_project_or_folder_parent_change_or_unknown_parent_stops_it(self):
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        project = {"project_id": "p", "folder_id": "111", "org_id": None, "deletion_policy": "ABANDON"}
        folder = {"display_name": "q", "parent": "folders/111"}
        cases = (
            ("google_project", project, dict(project, folder_id=None), ["update"], {"folder_id": True}),
            ("google_project", project, dict(project, folder_id=None, org_id="959"), ["update"], {}),
            ("google_project", dict(project, folder_id=None, org_id="959"), dict(project, org_id=None), ["update"], {}),
            # An abandoned project's replacement still names a new parent.
            ("google_project", project, dict(project, folder_id="222"), ["delete", "create"], {}),
            ("google_project", project, dict(project, folder_id="222"), ["create", "delete"], {}),
            ("google_folder", folder, dict(folder, parent="folders/222"), ["update"], {}),
            ("google_folder", folder, dict(folder, parent=None), ["update"], {"parent": True}),
        )
        for kind, before, after, actions, unknown in cases:
            status, err = self.run_guard(argv, self.moved(kind, before, after, actions, unknown))
            self.assertEqual(status, 3, (kind, before, after, actions, err))
            self.assertIn(f"moves {MODULE}.{kind}.queue", err)
            self.assertNotIn("terraform state rm", err)

    def test_a_project_change_that_keeps_its_parent_passes(self):
        argv = [f"--account={ACCOUNT}", f"--module={MODULE}", "--detached=" + record(QUEUE_WRITER)]
        before = {"project_id": "p", "folder_id": "111", "org_id": None, "labels": {"a": "1"}}
        for kind, b, a, actions in (
            ("google_project", before, dict(before, labels={"a": "2"}), ["update"]),
            ("google_project", None, before, ["create"]),
            ("google_folder", {"display_name": "q", "parent": "folders/111"},
             {"display_name": "r", "parent": "folders/111"}, ["update"]),
        ):
            status, err = self.run_guard(argv, self.moved(kind, b, a, actions))
            self.assertEqual(status, 0, (kind, actions, err))

    def test_the_account_creation_hint_is_one_shell_argument(self):
        module = """module.queues["tenant's $(touch x)"]"""
        plan = opt_in(module)
        account = f"{module}.google_service_account.dispatcher[0]"
        for rc in plan["resource_changes"]:
            if rc["address"] == account:
                rc["change"] = {"actions": ["create"], "before": None, "after": {}, "after_unknown": {"email": True}}
            elif "dispatcher-service" in rc["address"]:
                rc["change"]["after"] = {"template": [{}]}
                rc["change"]["after_unknown"] = {"template": [{"service_account": True}]}
        status, err = self.run_guard([f"--account={ACCOUNT}", f"--module={module}"], plan)
        self.assertEqual(status, 4, err)
        hint = next(line for line in err.splitlines() if "create it first" in line)
        command = hint.split("which plans ", 1)[1].split(" into a private directory", 1)[0]
        self.assertEqual(shlex.split(command), [f"-target={account}"])

    def test_each_address_to_forget_is_one_shell_argument(self):
        # A caller's for_each key can hold shell syntax; pasted, each line
        # must still run terraform state rm on exactly that address.
        module = """module.queues["tenant's $(touch x)"]"""
        path = os.path.join(TMP, "quoted.json")
        if os.path.exists(path):
            os.remove(path)
        status, err = self.run_guard([f"--account={ACCOUNT}", f"--module={module}", f"--record={path}"],
                                     deleted(*first_run(module + "."), module=module))
        self.assertEqual(status, 1, err)
        lines = [line for line in err.splitlines() if line.strip().startswith("terraform state rm")]
        self.assertEqual([shlex.split(line) for line in lines],
                         [["terraform", "state", "rm", a] for a in first_run(module + ".")])

    def test_entries_are_listed_to_forget_only_once_recorded(self):
        plan = deleted(HANDOFF[0])
        status, err = self.run_guard(ARGS[:2], plan)
        self.assertEqual(status, 2, err)
        self.assertIn("--record=FILE", err)
        self.assertNotIn("terraform state rm", err)
        unwritable = os.path.join(TMP, "no-such-dir", "detached.json")
        status, err = self.run_guard([*ARGS[:2], f"--record={unwritable}"], plan)
        self.assertEqual(status, 2, err)
        self.assertNotIn("terraform state rm", err)

    def test_another_attempts_record_is_refused(self):
        # An earlier attempt forgot its entries for an account since replaced,
        # so its record does not list what this attempt forgot.
        path = record(QUEUE_WRITER, dispatcher="dispatcher-zz99@p.iam.gserviceaccount.com", name="old.json")
        status, err = self.run_guard([*ARGS[:2], f"--detached={path}"], opt_in())
        self.assertEqual(status, 2, err)
        self.assertIn("another attempt", err)
        with open(record(QUEUE_WRITER, name="unbound.json")) as f:
            unbound = json.load(f)
        del unbound["dispatcher"]
        path = os.path.join(TMP, "unbound.json")
        with open(path, "w") as f:
            json.dump(unbound, f)
        self.assertEqual(self.run_guard([*ARGS[:2], f"--detached={path}"], opt_in())[0], 2)

    def test_a_secret_named_by_project_number_beside_a_safe_handoff_passes(self):
        # Secret Manager stores a secret's name with its project's number,
        # beside the project ID; the secret holds no grant, so it decides
        # nothing.
        plan = opt_in()
        secret = {"project": "p", "secret_id": "s", "name": "projects/123/secrets/s"}
        plan["resource_changes"].append({
            "address": "module.queue.google_secret_manager_secret.webhook", "type": "google_secret_manager_secret",
            "mode": "managed", "change": {"actions": ["no-op"], "before": secret, "after": secret,
                                          "after_unknown": {}}})
        status, err = self.run_guard(ARGS, plan)
        self.assertEqual(status, 0, err)

    def test_a_record_write_that_fails_leaves_the_record_as_it_was(self):
        first = record(QUEUE_WRITER, name="kept.json")
        with open(first) as f:
            before = f.read()
        real = guard.json.dump

        def broken(obj, f, **kw):
            f.write("{")
            raise OSError(28, "No space left on device")

        guard.json.dump = broken
        try:
            status, err = self.run_guard([*ARGS[:2], f"--detached={first}", f"--record={first}"], deleted(HANDOFF[0]))
        finally:
            guard.json.dump = real
        self.assertEqual(status, 2, err)
        self.assertNotIn("terraform state rm", err)
        with open(first) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([n for n in os.listdir(TMP) if n.startswith(".record-")], [])

    def test_the_record_is_one_file_that_only_grows(self):
        plan = deleted(HANDOFF[0])
        first = record(QUEUE_WRITER, name="first.json")
        # A second file, or a fresh record over the first, could later stand
        # in for the record that lists every forgotten grant.
        other = os.path.join(TMP, "second.json")
        status, err = self.run_guard([*ARGS[:2], f"--detached={first}", f"--record={other}"], plan)
        self.assertEqual(status, 2, err)
        self.assertIn("name different files", err)
        status, err = self.run_guard([*ARGS[:2], f"--record={first}"], plan)
        self.assertEqual(status, 2, err)
        self.assertIn("pass it with --detached", err)
        self.assertNotIn("terraform state rm", err)
        hard = os.path.join(TMP, "hard.json")
        os.link(first, hard)
        # A hard link would keep the old content once the record is replaced.
        for argv in ([f"--detached={first}", f"--record={first}"], [f"--detached={hard}"]):
            status, err = self.run_guard([*ARGS[:2], *argv], plan)
            self.assertEqual(status, 2, (argv, err))
            self.assertIn("hard links", err)
        os.remove(hard)
        link = os.path.join(TMP, "link.json")
        os.symlink(first, link)
        for argv in ([f"--detached={link}", f"--record={link}"], [f"--detached={link}"]):
            status, err = self.run_guard([*ARGS[:2], *argv], plan)
            self.assertEqual(status, 2, (argv, err))
            self.assertIn("is a link", err)
        status, err = self.run_guard([*ARGS[:2], f"--detached={first}", f"--record={first}"], plan)
        self.assertEqual(status, 1, err)
        with open(first) as f:
            self.assertEqual(len(json.load(f)["grants"]), 2, "the record grows to hold both runs' grants")

    def test_a_record_for_another_queue_or_unreadable_is_refused(self):
        for path in (record(QUEUE_WRITER, account="x@p.iam.gserviceaccount.com", name="a.json"),
                     record(QUEUE_WRITER, module="module.other", name="m.json"),
                     record(name="empty.json"),
                     record({"scope": "bucket=q", "role": "r"}, name="bad.json"),
                     os.path.join(TMP, "missing.json")):
            self.assertEqual(self.run_guard([*ARGS[:2], f"--detached={path}"], opt_in())[0], 2, path)
        garbled = os.path.join(TMP, "garbled.json")
        with open(garbled, "w") as f:
            f.write("not json")
        self.assertEqual(self.run_guard([*ARGS[:2], f"--detached={garbled}"], opt_in())[0], 2)


if __name__ == "__main__":
    unittest.main()
