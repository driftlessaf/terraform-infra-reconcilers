#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Tests check_dedicated_dispatcher.py's handling of missing evidence.

ci/tf-module-test.sh runs this before the checker, from the module.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_dedicated_dispatcher as checker  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from check_dispatcher_handoff import handoff_pattern  # noqa: E402


def run(argv, lines, with_fixture=True):
    with tempfile.TemporaryDirectory() as d:
        cwd = os.getcwd()
        os.chdir(d)
        try:
            if with_fixture:
                os.makedirs("tests")
                open(checker.TEST_FILE, "w").close()
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                return checker.main(argv, io.StringIO("".join(json.dumps(e) + "\n" for e in lines)))
        finally:
            os.chdir(cwd)


OTHER = {"@testfile": "tests/other.tftest.hcl", "@testrun": "x", "type": "test_plan", "test_plan": {}}


def plans(runs):
    return [{"@testfile": checker.TEST_FILE, "@testrun": r, "type": "test_plan", "test_plan": {}} for r in runs]


def states(runs):
    return [{"@testfile": checker.TEST_FILE, "@testrun": r, "type": "test_state", "test_state": {"root_module": {}}} for r in runs]


def run_judging_nothing(runs, applied=checker.REQUIRED_STATES):
    """Runs main over empty plans and states for runs with every judge
    passing, so the only problem left is a missing run or state."""
    with mock.patch.object(checker, "check", return_value=[]), \
            mock.patch.object(checker, "check_handoff", return_value=[]), \
            mock.patch.object(checker, "check_opt_in", return_value=[]), \
            mock.patch.object(checker, "check_detached", return_value=[]), \
            mock.patch.object(checker, "check_second", return_value=[]), \
            mock.patch.object(checker, "check_account_step", return_value=[]):
        return run(["--filter="], plans(runs) + states(applied))


def creates(*addresses):
    """A targeted plan creating addresses, each typed by its first part."""
    return {"resource_changes": [{"address": a, "type": a.split(".")[0], "change": {"actions": ["create"]}}
                                 for a in addresses]}


class AccountStep(unittest.TestCase):
    ACCOUNT = "google_service_account.dispatcher[0]"
    SUFFIX = "random_string.dispatcher[0]"

    def test_the_account_and_its_suffix_pass(self):
        self.assertEqual(checker.check_account_step(creates(self.ACCOUNT, self.SUFFIX)), [])

    def test_a_plan_without_the_suffix_fails(self):
        # A fixture that stops planning the suffix no longer shows step 1
        # passing over the real dependency.
        self.assertNotEqual(checker.check_account_step(creates(self.ACCOUNT)), [])

    def test_another_write_fails(self):
        plan = creates(self.ACCOUNT, self.SUFFIX, "google_project_default_service_accounts.this")
        self.assertNotEqual(checker.check_account_step(plan), [])


class MissingEvidence(unittest.TestCase):
    def test_empty_input_fails_for_the_whole_suite(self):
        self.assertEqual(run(["--filter="], []), 1)

    def test_empty_input_fails_when_the_fixture_is_selected(self):
        self.assertEqual(run(["--filter=" + checker.TEST_FILE], []), 1)

    def test_only_other_files_events_fail_for_the_whole_suite(self):
        self.assertEqual(run(["--filter="], [OTHER]), 1)

    def test_every_run_present_passes_when_the_judges_do(self):
        self.assertEqual(run_judging_nothing(checker.REQUIRED), 0)

    def test_one_expected_run_missing_fails(self):
        for missing in sorted(checker.EXPECTED):
            self.assertEqual(run_judging_nothing(checker.REQUIRED - {missing}), 1, missing)

    def test_the_second_plan_missing_fails(self):
        self.assertEqual(run_judging_nothing(checker.REQUIRED - {checker.SECOND_RUN}), 1)

    def test_one_applied_state_missing_fails(self):
        for missing in sorted(checker.REQUIRED_STATES):
            self.assertEqual(run_judging_nothing(checker.REQUIRED, checker.REQUIRED_STATES - {missing}), 1, missing)

    def test_another_selected_file_skips(self):
        self.assertEqual(run(["--filter=tests/other.tftest.hcl"], [OTHER]), 0)

    def test_a_renamed_fixture_fails_even_when_another_file_is_selected(self):
        self.assertEqual(run(["--filter=tests/other.tftest.hcl"], [OTHER], with_fixture=False), 1)

    def test_an_unknown_argument_fails(self):
        self.assertEqual(run(["-filter=x"], []), 2)


def revoke(address):
    member = "serviceAccount:" + checker.SHARED
    return {"address": address, "change": {"actions": ["update"], "before": {"member": member}, "after": {"member": "serviceAccount:" + checker.DEDICATED}}}


class Handoff(unittest.TestCase):
    def test_a_plan_the_guard_would_not_recognise_fails(self):
        self.assertNotEqual(checker.check_opt_in({"resource_changes": [revoke(a) for a in checker.HANDOFF]}), [])

    def test_exactly_the_forgotten_entries_pass(self):
        self.assertEqual(checker.check_handoff({"resource_changes": [revoke(a) for a in checker.HANDOFF]}), [])

    def test_a_revocation_the_handoff_misses_fails(self):
        plan = {"resource_changes": [revoke(a) for a in checker.HANDOFF] + [revoke("module.reconciler[0].module.this.google_project_iam_member.trace-writer[0]")]}
        self.assertEqual(len(checker.check_handoff(plan)), 1)

    def test_an_entry_the_opt_in_no_longer_revokes_fails(self):
        self.assertEqual(len(checker.check_handoff({"resource_changes": [revoke(a) for a in checker.HANDOFF[1:]]})), 1)

    def test_a_deletion_the_guard_refuses_fails(self):
        # main() would exit 3 on this plan for every caller.
        deleted = {"address": "google_spanner_database.x", "type": "google_spanner_database",
                   "change": {"actions": ["delete"], "before": {"name": "db"}, "after": None}}
        plan = {"resource_changes": [revoke(a) for a in checker.HANDOFF] + [deleted]}
        self.assertEqual(len(checker.check_handoff(plan)), 1)

    def test_an_unknown_grant_field_fails(self):
        unknown = {"address": "google_project_iam_member.x", "type": "google_project_iam_member",
                   "change": {"actions": ["update"], "before": {"member": "serviceAccount:" + checker.SHARED},
                              "after": {"member": "serviceAccount:" + checker.SHARED},
                              "after_unknown": {"project": True}}}
        plan = {"resource_changes": [revoke(a) for a in checker.HANDOFF] + [unknown]}
        self.assertNotEqual(checker.check_handoff(plan), [])

    def test_the_handoff_run_is_required(self):
        self.assertEqual(run_judging_nothing(set(checker.EXPECTED)), 1)

    def test_every_forgotten_entry_is_one_the_command_hands_over(self):
        pattern = handoff_pattern(".")
        self.assertEqual([a for a in checker.HANDOFF if not pattern.match(a)], [])



TELEMETRY = sorted(a for a, _ in checker.RECONCILER_OBSERVABILITY)


def held(address):
    return {"project": "fixture-project", "role": dict(checker.RECONCILER_OBSERVABILITY)[address],
            "member": "serviceAccount:" + checker.SHARED}


def kept(address, actions=("no-op",), after=None):
    return {"address": address, "type": "google_project_iam_member",
            "change": {"actions": list(actions), "before": held(address), "after": after or held(address)}}


class SecondPlan(unittest.TestCase):
    """check_opt_in is patched out: it reads the services, which these
    plans leave out to keep each case to the memberships it is about."""

    def judge(self, changes):
        applied = {a: held(a) for a in TELEMETRY}
        with mock.patch.object(checker, "check_opt_in", return_value=[]):
            return checker.check_second(applied, {"resource_changes": changes})

    def test_every_membership_kept_passes(self):
        self.assertEqual(self.judge([kept(a) for a in TELEMETRY]), [])

    def test_a_replaced_membership_fails(self):
        changes = [kept(a) for a in TELEMETRY[1:]] + [kept(TELEMETRY[0], ("create", "delete"))]
        self.assertNotEqual(self.judge(changes), [])

    def test_a_membership_on_another_project_fails(self):
        other = dict(held(TELEMETRY[0]), project="other-project")
        changes = [kept(a) for a in TELEMETRY[1:]] + [kept(TELEMETRY[0], ("update",), other)]
        self.assertNotEqual(self.judge(changes), [])

    def test_a_deleted_project_fails(self):
        project = {"address": "google_project.x", "type": "google_project",
                   "change": {"actions": ["delete"], "before": {"project_id": "fixture-project"}, "after": None}}
        self.assertNotEqual(self.judge([kept(a) for a in TELEMETRY] + [project]), [])

    def test_a_binding_dropping_the_forgotten_writer_grant_fails(self):
        # The detached writer has no address in the second plan, so only the
        # record the handoff wrote shows this binding drops its grant.
        writer = 'google_storage_bucket_iam_member.queue-writers["extra-0"]'
        grant = {"bucket": "fixture-queue", "role": "roles/storage.objectUser",
                 "member": "serviceAccount:" + checker.SHARED, "condition": []}
        binding = {"address": "google_storage_bucket_iam_binding.queue", "type": "google_storage_bucket_iam_binding",
                   "change": {"actions": ["create"], "before": None, "after_unknown": {},
                              "after": {"bucket": "fixture-queue", "role": "roles/storage.objectUser",
                                        "members": ["serviceAccount:" + checker.DEDICATED], "condition": []}}}
        applied = {a: held(a) for a in TELEMETRY}
        applied[writer] = grant
        with mock.patch.object(checker, "check_opt_in", return_value=[]):
            self.assertNotEqual(checker.check_second(applied, {"resource_changes": [kept(a) for a in TELEMETRY] + [binding]}), [])
            self.assertEqual(checker.check_second(applied, {"resource_changes": [kept(a) for a in TELEMETRY]}), [])

    def test_a_membership_missing_from_the_plan_fails(self):
        self.assertNotEqual(self.judge([kept(a) for a in TELEMETRY[1:]]), [])


class Detached(unittest.TestCase):
    def test_the_applied_state_minus_the_handoff_passes(self):
        applied = {a: {} for a in checker.HANDOFF + ["kept.resource"]}
        self.assertEqual(checker.check_detached(applied, {"kept.resource": {}}), [])

    def test_a_forgotten_entry_left_in_state_fails(self):
        applied = {a: {} for a in checker.HANDOFF + ["kept.resource"]}
        self.assertNotEqual(checker.check_detached(applied, {"kept.resource": {}, checker.HANDOFF[0]: {}}), [])

    def test_another_entry_missing_fails(self):
        applied = {a: {} for a in checker.HANDOFF + ["kept.resource"]}
        self.assertNotEqual(checker.check_detached(applied, {}), [])


if __name__ == "__main__":
    unittest.main()
