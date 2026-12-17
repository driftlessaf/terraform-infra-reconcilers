#!/usr/bin/env python3
# Copyright 2026 Chainguard, Inc.
# SPDX-License-Identifier: Apache-2.0
"""Refuse a saved plan that revokes any grant of the shared service account.

Run it on the plan that turns on dedicated_dispatcher_service_account for a
queue that already exists (README, "Moving an existing queue's dispatcher to
its own account"), naming the queue's module call by its address in the plan:

  (
    set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
    terraform plan -out="$plans/handoff.tfplan" &&
    terraform show -json "$plans/handoff.tfplan" >"$plans/handoff.json" &&
    python3 check_dispatcher_handoff.py <"$plans/handoff.json" --account=SHARED_EMAIL --module=module.my-queue \
        --record=detached.json
  )

and, after its entries are forgotten, on every replan until the cutover,
with the record that run wrote:

  (
    set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
    terraform plan -out="$plans/handoff.tfplan" &&
    terraform show -json "$plans/handoff.tfplan" >"$plans/handoff.json" &&
    python3 check_dispatcher_handoff.py <"$plans/handoff.json" --account=SHARED_EMAIL --module=module.my-queue \
        --detached=detached.json &&
    terraform apply "$plans/handoff.tfplan"
  )

A saved plan and its JSON hold inputs and prior state, secrets included, so
they stay in a private directory the trap removes, and the check reads the
JSON only once terraform show has succeeded: a check fed by a failing show
could write the record and list entries to forget from output it printed
before failing.

First it checks that the plan is that opt-in, for that queue and that account:
a complete plan (no -target), in which the module's reconciler service runs as
SHARED_EMAIL and its dispatcher service moves from SHARED_EMAIL to the
dispatcher account the module creates, named by an email the plan knows. A
real plan knows it only once the account exists, so the README creates the
account first, with a targeted plan that this check, run with
--create-account, refuses (exit 3) unless its only write is that account:

  (
    set -o pipefail && plans=$(mktemp -d) && trap 'rm -rf "$plans"' EXIT &&
    terraform plan -out="$plans/account.tfplan" \
      -target='module.my-queue.google_service_account.dispatcher[0]' &&
    terraform show -json "$plans/account.tfplan" >"$plans/account.json" &&
    python3 check_dispatcher_handoff.py <"$plans/account.json" --create-account --module=module.my-queue &&
    terraform apply "$plans/account.tfplan"
  )

Each command runs only when the one before it succeeded, so a refused plan
is never applied, and the saved plan, which holds inputs and prior state,
stays in a private directory removed when the command ends.

-target also plans what the account depends on, a module call's depends_on
included, so without the check the targeted apply could write a pending
change, such as one that disables the shared account, before the handoff's
plan is checked. Anything else exits 4, since "nothing is revoked" says nothing
about a plan that leaves the queue out or a dispatcher whose account it can't
name.

A grant is a member's role on a resource, under a condition, whichever of an
IAM member, binding or policy holds it. Resources are compared by their
canonical names, so `projects/p` and `p`, or a service's full name and its
project, location and short name, are the same resource. Every resource change
whose prior state holds a grant of serviceAccount:SHARED_EMAIL that its planned
state does not, or that is deleted or replaced, is a revocation. So is an IAM
binding or policy the plan creates or updates that drops a grant the account
holds at any address, as the provider writes it: a binding replaces the members
of its role under its condition, and a policy every binding on its resource.
Deleting one is such a write too: a binding's delete removes its role under its
condition whatever members its prior state lists, which a plan made with
-refresh=false can leave stale, and a policy's writes an empty policy. A
google_bigquery_dataset whose access list the plan creates or changes is
such a write as well: the provider writes the list whole, so every grant on
the dataset the list leaves out, by user_by_email or iam_member, is dropped.
A plan can't show whether the account belongs to a group, domain, special
group or principal set, so a write that drops or changes such an entry, or
deletes a dataset that has one, stops the check (exit 3) too, and so does any
IAM member, binding or policy write, on any resource, that removes such a
member: deleting a dataset's IAM binding whose only member is a group removes
that role from the dataset's access list. An authoritative binding or policy
on a resource that already exists is refused (exit 3) unless the write is an
update that keeps every member its prior state lists: creating one replaces
the role's live members, a group among them, which no plan shows. So is one
whose resource is unknown at plan: a computed name can resolve to an existing
resource at apply. Run such a change separately, before or after the handoff.
Writing it revokes the grant even when the address that records the grant plans
a no-op. A planned grant field unknown at plan, a policy that does not parse, a
resource the check cannot tell apart from one the account holds a grant on
(such as a project named by number), or two writes deciding the same grant
stop the check (exit 3): it cannot tell whether the grant survives. The shared account keeps running the
reconciler, so any revocation fails, each listed by the address state holds it
at, before any moved block.

A google_project whose folder_id or org_id, or a google_folder whose parent,
the plan changes or leaves unknown, exits 3 too: moving a project or folder
in place deletes nothing, but IAM stops inheriting the old parent's grants,
which can be how the shared account reaches what the reconciler uses. Move
it separately, before or after the handoff.

A plan that deletes or replaces one of the module's dispatcher services (a
-replace, or a region removed) exits 4 as well: that service holds the
traffic pin on the revision still running as SHARED_EMAIL.

Exits 1, telling the operator to forget them with terraform state rm, only when
--record names a file it has written and every revocation is one of that
module's dispatcher entries: its observability
members, its run.invoker grants on the target and the error broker, and its
queue-writer grant. Each is marked for step 7: kept, when another address in
the plan still holds the same grant (the reconciler's observability members,
or another queue sharing the account and error broker), or else a candidate
to remove by hand once nothing outside this plan, such as a queue in another
workspace, uses it. Exits 3, recommending no state removal, when
anything else is revoked: the module's own reconciler service, a grant the
caller owns, or another queue's. Forgetting such an entry would leave the grant
live with no resource left to revoke it.

A forgotten entry's grant stays live, and the old revision serves through it
until the cutover, but no later plan shows it: an IAM binding or policy that
drops it would pass as revoking nothing. So with --record=FILE, the run that
exits 1 writes each grant it lists (resource, role and condition) to FILE,
and every later run takes it back with --detached=FILE, counting those grants
as held, so a write that drops one stops the plan (exit 3). A plan that
revokes nothing without --detached is a replan after the entries were
forgotten, so it exits 4. Listing entries to forget without --record, or with
a record it can't write, exits 2, since a forgotten grant no record holds is
in no state at all. A record for another account, module or dispatcher account
(an earlier attempt's), or one that does not parse, exits 2. So does a record
that a link names, --record and --detached naming different files, or
--record over an existing file without --detached naming it: the handoff has
one record, which only grows, so a later run can't be handed a copy that
leaves out grants an earlier run listed to forget. A record with more than
one hard link is refused too, before it is read or replaced. The record is
trusted state: keep it at the same path through the handoff.
"""

import contextlib
import json
import os
import re
import shlex
import sys
import tempfile

# The module's own reconciler service, under whatever name the caller gives
# the module: <caller>.module.reconciler[0].module.this, or
# <caller>.module.reconciler.module.this in state from before its count. Its
# grants are the shared account's own, so they are never forgotten.
RECONCILER = re.compile(r"(^|\.)module\.reconciler(\[0\])?\.module\.this\.")

# The dispatcher's entries, relative to the module call, in every address state
# can hold them at: before module.dispatcher-service's count, before
# queue-writers was keyed by role (the shared account was position 2 or later,
# after the receiver and dispatcher), and from inside the old workqueue module.
DISPATCHER_ENTRIES = (
    r'module\.dispatcher-service(\[0\])?\.module\.this\.google_project_iam_member\.'
    r'(metrics-writer|trace-writer|profiler-writer|observability)(\[0\])?',
    r'(module\.workqueue\[0\]\.)?module\.dispatcher-calls-(target|error-broker)\["[^"]+"\]\.'
    r'google_cloud_run_v2_service_iam_member\.authorize-calls',
    r'google_storage_bucket_iam_member\.queue-writers\[("extra-[0-9]+"|[2-9]|[1-9][0-9]+)\]',
)


def handoff_pattern(module):
    """The addresses the handoff may forget under module, or under the root
    configuration when module is "."."""
    prefix = "" if module == "." else re.escape(module) + r"\."
    return re.compile("^" + prefix + "(" + "|".join(DISPATCHER_ENTRIES) + ")$")


# The entries every first opt-in revokes: the shared account's queue-bucket
# writer grant and its invoker grant on the target.
FIRST_RUN_ENTRIES = {
    "queue-bucket writer grant (queue-writers)": DISPATCHER_ENTRIES[2],
    "invoker grant on the target (dispatcher-calls-target)":
        r'(module\.workqueue\[0\]\.)?module\.dispatcher-calls-target\["[^"]+"\]\.'
        r'google_cloud_run_v2_service_iam_member\.authorize-calls',
}


def first_run_gaps(revoked, module):
    """The FIRST_RUN_ENTRIES that no address in revoked is."""
    prefix = "" if module == "." else re.escape(module) + r"\."
    return [name for name, entry in FIRST_RUN_ENTRIES.items()
            if not any(re.match("^" + prefix + entry + "$", a) for a in revoked)]


def queue_writers(revoked, module):
    """The queue-bucket writer addresses in revoked."""
    prefix = "" if module == "." else re.escape(module) + r"\."
    pattern = re.compile("^" + prefix + DISPATCHER_ENTRIES[2] + "$")
    return sorted(a for a in revoked if pattern.match(a))


def forget_order(revoked, module):
    """revoked's addresses, FIRST_RUN_ENTRIES' first.

    The queue writer leads. Once it is forgotten every retry without the
    record fails first_run_gaps, however many of the per-region target grants
    remain, so the order is safe to interrupt only while the plan revokes one
    queue-writer address: the module adds the shared account to the bucket
    once, and its legacy index and extra-N key are one entry under two names."""
    prefix = "" if module == "." else re.escape(module) + r"\."
    first = [re.compile("^" + prefix + entry + "$") for entry in FIRST_RUN_ENTRIES.values()]
    rank = lambda a: next((i for i, p in enumerate(first) if p.match(a)), len(first))
    return sorted(revoked, key=lambda a: (rank(a), a))


# The fields that name what a grant is on, across the IAM resources a queue
# and its callers declare. Each is compared as planned.
SCOPE_FIELDS = (
    "project", "folder", "org_id", "bucket", "name", "location", "service",
    "crypto_key_id", "key_ring_id", "secret_id", "topic", "subscription",
    "dataset_id", "table_id", "repository", "service_account_id", "instance",
    "region", "zone",
)


# Fields that name the same thing under another key in some IAM resources:
# the Cloud Run v1 resources' service is the v2 resources' name.
SCOPE_ALIASES = {"service": "name", "region": "location", "zone": "location"}

# A full resource name, optionally with its service host or an API version,
# such as projects/p/locations/l/services/s, projects/p/secrets/s, or the
# v1/projects/p/locations/l/services/s the v1 Cloud Run IAM resources store in
# state.
FULL_NAME = re.compile(r"^(?://[^/]+/)?(?:v1/)?projects/([^/]+)"
                       r"(?:/(?:locations|regions|zones)/([^/]+))?(?:/[^/]+/([^/]+))?$")

# Collection prefixes a scope field may carry.
SCOPE_PREFIXES = {
    "project": re.compile(r"^projects/([^/]+)$"),
    "folder": re.compile(r"^folders/([^/]+)$"),
    "org_id": re.compile(r"^organizations/([^/]+)$"),
    "bucket": re.compile(r"^(?:b/|projects/_/buckets/)([^/]+)$"),
}


class Unresolved(Exception):
    """A grant field whose planned value is unknown or unreadable."""


def condition_key(condition):
    """One spelling of an IAM condition, from a member's or binding's condition
    block (a list of at most one) or a policy binding's condition object; None
    when there is none. The provider tells bindings apart by role and the
    condition's expression, title and description."""
    if isinstance(condition, list):
        if len(condition) > 1:
            raise Unresolved("condition")
        condition = condition[0] if condition else None
    if not condition:
        return None
    if not isinstance(condition, dict):
        raise Unresolved("condition")
    return json.dumps({k: condition.get(k) or "" for k in ("expression", "title", "description")}, sort_keys=True)


def scope_of(value):
    """The resource value grants on, canonically: (field, value) pairs sorted,
    with full names split into project, location and short name and
    collection prefixes dropped. Raises Unresolved when two fields name
    different projects or locations."""
    scope = {}

    def put(key, v):
        if scope.get(key, v) != v:
            raise Unresolved(f"{key} named two ways")
        scope[key] = v

    for key in SCOPE_FIELDS:
        v = value.get(key)
        if v is None:
            continue
        key = SCOPE_ALIASES.get(key, key)
        if isinstance(v, str):
            prefix = SCOPE_PREFIXES.get(key)
            m = prefix.match(v) if prefix else None
            if m:
                v = m.group(1)
            elif (m := FULL_NAME.match(v)) and m.group(3):
                put("project", m.group(1))
                if m.group(2):
                    put("location", m.group(2))
                v = m.group(3)
            elif key == "name" and "/" in v:
                # Cloud Run's IAM resources also take project/location/name
                # and location/name.
                parts = v.split("/")
                if not all(parts) or len(parts) > 3:
                    raise Unresolved(f"name {v!r} does not parse")
                if len(parts) == 3:
                    put("project", parts[0])
                put("location", parts[-2])
                v = parts[-1]
        put(key, v)
    # A dataset ID is unique in its project, and only the dataset itself
    # records its location, not the IAM entries on it or its tables.
    if "dataset_id" in scope:
        scope.pop("location", None)
    return tuple(sorted(scope.items()))


def may_be_same(a, b):
    """Whether two different scopes may name one resource: equal but for a
    project named by number in one and by ID in the other, or a project or
    location that one leaves to the provider's default."""
    if a == b:
        return False
    a, b = dict(a), dict(b)
    for key in ("project", "location"):
        va, vb = a.pop(key, None), b.pop(key, None)
        if va is None or vb is None or va == vb:
            continue
        if key == "project" and str(va).isdigit() != str(vb).isdigit():
            continue
        return False
    return a == b


# The fields of an IAM policy's JSON. The provider decodes policy_data into
# a Go struct, and encoding/json matches a key to a field ignoring case and
# keeps the last of several matches, so "Bindings" after "bindings" replaces
# the list this check reads.
POLICY_FIELDS = {f.casefold(): f for f in (
    "auditConfigs", "auditLogConfigs", "bindings", "condition", "description", "etag", "exemptedMembers",
    "expression", "logType", "members", "role", "service", "title", "version")}


def policy_object(pairs):
    """A JSON object of policy_data, refused when two of its keys, or a key
    and a policy field, differ only in case."""
    seen = set()
    for key, _ in pairs:
        folded = key.casefold()
        if folded in seen or POLICY_FIELDS.get(folded, key) != key:
            raise ValueError(f"policy_data key {key!r} can decode as another field")
        seen.add(folded)
    return dict(pairs)


# BigQuery keeps a dataset's grants in its access list: google_bigquery_dataset
# writes the whole list, and google_bigquery_dataset_access one entry of it.
# The list's basic roles are the predefined dataset roles under other names.
DATASET_ROLES = {"READER": "roles/bigquery.dataViewer", "WRITER": "roles/bigquery.dataEditor",
                 "OWNER": "roles/bigquery.dataOwner"}


def access_entries(value, member):
    """The (role, condition) pairs of member's entries in a dataset's access
    list, or in a single access entry, naming member by iam_member or by
    user_by_email, which BigQuery compares ignoring case."""
    email = member.split(":", 1)[1].casefold()
    entries = value.get("access")
    if entries is None:
        entries = [value] if "user_by_email" in value or "iam_member" in value else []
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise Unresolved("access")
    return {(DATASET_ROLES.get(e.get("role"), e.get("role")), condition_key(e.get("condition")))
            for e in entries
            if e.get("iam_member") == member or (e.get("user_by_email") or "").casefold() == email}


def indirect_entries(value):
    """The entries of a dataset's access list that may grant a member through
    a group, a domain, a special group or another principal set, as JSON
    strings. Nothing in a plan shows whether the account belongs to one."""
    entries = value.get("access") if isinstance(value, dict) else None
    if not isinstance(entries, list):
        return set()
    return {json.dumps(e, sort_keys=True) for e in entries
            if isinstance(e, dict) and (e.get("group_by_email") or e.get("domain") or e.get("special_group")
                                        or (e.get("iam_member") and not str(e["iam_member"]).startswith(
                                            ("user:", "serviceAccount:"))))}


# A member that names one identity: removing it cannot take a grant another
# identity holds through it. Every other member (group:, domain:,
# principalSet:, allAuthenticatedUsers, projectViewer: and the like) may
# include the account, which nothing in a plan shows.
SINGLE_IDENTITY = ("user:", "serviceAccount:", "deleted:", "principal://")


def indirect_members(value, unknown=None):
    """The (role, condition, member) memberships of value, an IAM member,
    binding or policy, or a dataset access entry or list, that may grant the
    account through a group, domain or other principal set. Raises Unresolved
    when value holds such a membership it cannot read."""
    if not isinstance(value, dict):
        return set()
    unknown = unknown if isinstance(unknown, dict) else {}
    if any(unknown.get(k) for k in ("member", "members", "policy_data", "role", "condition")):
        raise Unresolved("members, policy_data, role or condition")
    found = {("access", e, None) for e in indirect_entries(value)}
    if "access" not in value and any(value.get(k) for k in ("group_by_email", "domain", "special_group", "iam_member")):
        found |= {("access", e, None) for e in indirect_entries({"access": [value]})}
    role, condition = value.get("role"), condition_key(value.get("condition"))
    for m in ([value.get("member")] if value.get("member") else []) + list(value.get("members") or []):
        if isinstance(m, str) and not m.startswith(SINGLE_IDENTITY):
            found.add((role, condition, m))
    policy = value.get("policy_data")
    if policy:
        try:
            for b in json.loads(policy, object_pairs_hook=policy_object).get("bindings", []):
                found |= {(b["role"], condition_key(b.get("condition")), m) for m in b["members"]
                          if not m.startswith(SINGLE_IDENTITY)}
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            raise Unresolved("policy_data") from e
    return found


def drops_indirect(rc):
    """Whether rc, an IAM entry or dataset access write, removes a membership
    that may grant the account through a group, domain or principal set, or
    leaves one it held unreadable. Deleting an IAM binding removes its role
    from the resource, a dataset's included, whatever members it listed."""
    kind = rc.get("type") or ""
    if rc.get("mode", "managed") != "managed" or not (IAM_ENTRY.search(kind) or kind == "google_bigquery_dataset_access"):
        return False
    change = rc.get("change") or {}
    actions = change.get("actions") or []
    if not ({"create", "update", "delete"} & set(actions)):
        return False
    try:
        before = indirect_members(change.get("before"))
    except Unresolved:
        return True
    if not before:
        return False
    if "delete" in actions:
        return True
    try:
        after = indirect_members(change.get("after"), change.get("after_unknown"))
    except Unresolved:
        return True
    return bool(before - after)


def memberships(value):
    """Every (role, condition, member) an IAM binding or policy value lists."""
    if not isinstance(value, dict):
        return set()
    found = {(value.get("role"), condition_key(value.get("condition")), m)
             for m in value.get("members") or []}
    policy = value.get("policy_data")
    if policy:
        try:
            for b in json.loads(policy, object_pairs_hook=policy_object).get("bindings", []):
                found |= {(b["role"], condition_key(b.get("condition")), m) for m in b["members"]}
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            raise Unresolved("policy_data") from e
    return found


def unproven_authoritative(rc):
    """Whether rc writes an authoritative IAM binding or policy on a resource
    that already exists without showing that every live member survives. The
    provider reads the live members, which may include a group granting the
    account, and replaces them: a create has no prior state to show them, a
    delete removes them whatever its prior state lists, and an update keeps
    them only if it keeps every member its refreshed prior state lists. A
    resource unknown at plan is no proof the plan creates it: a computed
    value, such as a terraform_data output, can resolve to an existing one at
    apply, so such a write is refused like any other."""
    if authoritative(rc) not in ("binding", "policy"):
        return False
    change = rc.get("change") or {}
    actions = set(change.get("actions") or [])
    if not ({"create", "update", "delete"} & actions):
        return False
    unknown = change.get("after_unknown") if isinstance(change.get("after_unknown"), dict) else {}
    if actions != {"update"} or not isinstance(change.get("before"), dict):
        return True
    if any(unknown.get(k) for k in ("members", "policy_data", "role", "condition")):
        return True
    try:
        return bool(memberships(change["before"]) - memberships(change.get("after")))
    except Unresolved:
        return True


def grants(value, unknown, member):
    """The (scope, role, condition) grants of member that value holds. unknown
    is the matching after_unknown, or None for a prior state. Raises
    Unresolved when a field that decides a grant is unknown or a policy does
    not parse."""
    if not isinstance(value, dict):
        return set()
    unknown = unknown if isinstance(unknown, dict) else {}
    deciding = list(SCOPE_FIELDS) + ["role", "condition", "member", "members", "policy_data", "access",
                                     "user_by_email", "iam_member"]
    if any(unknown.get(k) for k in deciding):
        raise Unresolved(", ".join(k for k in deciding if unknown.get(k)))
    entries = access_entries(value, member)
    # A value that can't hold a grant of member decides nothing, whatever its
    # name: a secret's name holds its project's number beside its project ID,
    # which scope_of would refuse as one project named two ways.
    if not value.get("policy_data") and not entries and value.get("member") != member \
            and member not in (value.get("members") or []):
        return set()
    scope = scope_of(value)
    found = {(scope, role, condition) for role, condition in entries}
    if value.get("member") == member or member in (value.get("members") or []):
        found.add((scope, value.get("role"), condition_key(value.get("condition"))))
    policy = value.get("policy_data")
    if policy:
        try:
            bindings = json.loads(policy, object_pairs_hook=policy_object).get("bindings", [])
            for b in bindings:
                if member in b["members"]:
                    found.add((scope, b["role"], condition_key(b.get("condition"))))
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            raise Unresolved("policy_data") from e
    return found


def authoritative(rc):
    """"binding" or "policy" for a managed IAM binding or policy resource,
    which replaces the live members of its role or every role on its scope
    when it is written, "access" for a dataset, whose access list replaces
    every grant on it, else None."""
    if rc.get("mode", "managed") != "managed":
        return None
    # A plan's resource_changes carry type; the address's second-to-last part,
    # once any instance key is dropped, is the same.
    parts = re.sub(r"\[[^\]]*\]$", "", rc["address"]).rsplit(".", 2)
    kind = rc.get("type") or (parts[-2] if len(parts) > 1 else "")
    if kind == "google_bigquery_dataset":
        return "access"
    for suffix, name in (("_iam_binding", "binding"), ("_iam_policy", "policy")):
        if kind.endswith(suffix):
            return name
    return None


def replaced(rc, member, account_grants):
    """(decided, lost): the grants of member, whatever address holds them, whose
    live membership writing rc, an authoritative binding or policy being
    created, updated or deleted, decides, and those it drops. A binding writes the
    member list of its role under its condition on its resource, a policy
    every binding on its resource. Deleting a binding removes its role under
    its condition outright, and deleting a policy writes an empty one, so a
    change with a delete among its actions drops every grant it decides, by the
    prior state's resource, role and condition, whatever members that state
    lists: a plan made with -refresh=false can hold a stale list without a
    grant that is live, such as a forgotten one. Raises Unresolved when the
    resource, role, condition or members it writes are unknown at plan and
    could decide a grant member holds, or when its resource may be one member
    holds a grant on under another spelling the check cannot resolve."""
    kind = authoritative(rc)
    change = rc.get("change") or {}
    actions = change.get("actions") or []
    if kind is None or not ({"create", "update", "delete"} & set(actions)):
        return set(), set()
    if kind == "access" and actions == ["update"] and not (change.get("after_unknown") or {}).get("access") \
            and (change.get("before") or {}).get("access") == (change.get("after") or {}).get("access"):
        # An update that leaves the access list as it is, such as a new
        # description, doesn't write it.
        return set(), set()
    if kind == "access":
        # The account may read the dataset through a group, domain or special
        # group entry, which no plan can resolve to its members: a write that
        # drops or changes one, or a delete of a dataset that has one, may
        # take the account's only read grant.
        before = change.get("before") if isinstance(change.get("before"), dict) else {}
        after = set() if "delete" in actions else indirect_entries(change.get("after"))
        if indirect_entries(before) - after:
            raise Unresolved("access entry that may grant the account through a group, domain or special group")
    decided, lost = set(), set()
    if "delete" in actions:
        # Each action is a write of its own, in order: a replacement's delete
        # drops the grants it decides whether the create comes before it or
        # after, and a create that fails leaves them dropped.
        before = change.get("before") if isinstance(change.get("before"), dict) else {}
        if kind == "binding":
            written = {(before.get("role"), condition_key(before.get("condition")))}
        else:
            written = {(g[1], g[2]) for g in account_grants}
        decided, lost = decide(scope_of(before), written, set(), account_grants)
    if not ({"create", "update"} & set(actions)):
        return decided, lost
    after_decided, after_lost = written_after(kind, change, member, account_grants)
    return decided | after_decided, lost | after_lost


def written_after(kind, change, member, account_grants):
    """(decided, lost) for the create or update of an authoritative binding
    or policy, from its planned state."""
    after = change.get("after") if isinstance(change.get("after"), dict) else {}
    unknown = change.get("after_unknown") if isinstance(change.get("after_unknown"), dict) else {}
    roles = {g[1] for g in account_grants}
    scope_unknown = any(unknown.get(k) for k in SCOPE_FIELDS)
    if kind == "binding":
        held_role = after.get("role") in roles
        if unknown.get("role") or (held_role and (scope_unknown or unknown.get("condition") or unknown.get("members"))):
            raise Unresolved("role, condition, members or scope")
        written = {(after.get("role"), condition_key(after.get("condition")))}
        kept = written if member in (after.get("members") or []) else set()
    else:
        if unknown.get("policy_data") or unknown.get("access") or scope_unknown:
            raise Unresolved("policy_data, access or scope")
        kept = {(g[1], g[2]) for g in grants(after, unknown, member)}
        written = {(g[1], g[2]) for g in account_grants}
    return decide(scope_of(after), written, kept, account_grants)


def decide(scope, written, kept, account_grants):
    """(decided, lost) for a write of the (role, condition) pairs written on
    scope that leaves member in those of kept."""
    if any(may_be_same(scope, g[0]) and (g[1], g[2]) in written for g in account_grants):
        raise Unresolved("a resource that may be one a grant is held on, under another name")
    decided = {g for g in account_grants if g[0] == scope and (g[1], g[2]) in written}
    return decided, {g for g in decided if (g[1], g[2]) not in kept}


def analyse(plan, account, detached=frozenset()):
    """(revoked, unresolved, held): revoked maps the state address of each
    change that revokes a grant of account to the grants it revokes, an
    authoritative binding or policy write that would drop one held at another
    address included; unresolved lists the changes whose planned grants can't
    be read; held maps each grant the plan keeps to the addresses that keep
    it. detached are live grants of account that state no longer records,
    whose entries were forgotten: a write that drops one revokes it."""
    member = f"serviceAccount:{account}"
    revoked, unresolved, held = {}, [], {}
    account_grants = set(detached)
    for rc in plan.get("resource_changes", []):
        change = rc.get("change") or {}
        for side, unknown in (("before", None), ("after", change.get("after_unknown"))):
            try:
                account_grants |= grants(change.get(side), unknown, member)
            except Unresolved:
                pass
    deciders = {}
    for rc in plan.get("resource_changes", []):
        state_address = rc.get("previous_address") or rc["address"]
        try:
            decided, lost = replaced(rc, member, account_grants)
        except Unresolved:
            unresolved.append(state_address)
            continue
        for grant in decided:
            deciders.setdefault(grant, set()).add(state_address)
        if lost:
            revoked.setdefault(state_address, set()).update(lost)
    # The account may hold a grant through a group or other principal set
    # that no plan resolves, so a write that removes such a membership may
    # take a grant this check never saw.
    for rc in plan.get("resource_changes", []):
        if drops_indirect(rc) or unproven_authoritative(rc):
            unresolved.append(rc.get("previous_address") or rc["address"])
    # Two writes that each set a grant's membership leave it to apply order.
    for addresses in deciders.values():
        if len(addresses) > 1:
            unresolved.extend(addresses)
    for rc in plan.get("resource_changes", []):
        change = rc.get("change") or {}
        actions = change.get("actions") or []
        address = rc["address"]
        state_address = rc.get("previous_address") or address
        try:
            before = grants(change.get("before"), None, member)
        except Unresolved:
            unresolved.append(state_address)
            continue
        if "delete" in actions:
            after = set()
        else:
            try:
                after = grants(change.get("after"), change.get("after_unknown"), member)
            except Unresolved:
                if before:
                    unresolved.append(state_address)
                continue
        for grant in after:
            held.setdefault(grant, set()).add(address)
        lost = before - after
        if lost:
            revoked.setdefault(state_address, set()).update(lost)
    return revoked, sorted(set(unresolved)), held


# The resources a grant can be on, by type, and the fields of each that name
# it in the scope its IAM resources give: a bucket's name is their bucket.
# Deleting one deletes every grant on it, whatever its IAM entries plan. Any
# other type a plan deletes is refused while the account holds a grant, since
# nothing here can tell its scope apart from theirs.
GRANT_TARGETS = {
    "google_storage_bucket": {"name": "bucket"},
    "google_pubsub_subscription": {"name": "subscription", "project": "project"},
    "google_artifact_registry_repository": {"repository_id": "repository", "location": "location",
                                            "project": "project"},
    "google_bigquery_dataset": {"dataset_id": "dataset_id", "project": "project"},
    "google_bigquery_table": {"dataset_id": "dataset_id", "table_id": "table_id", "project": "project"},
    "google_cloud_run_v2_service": {"name": "name", "location": "location", "project": "project"},
    "google_cloud_run_service": {"name": "name", "location": "location", "project": "project"},
    "google_secret_manager_secret": {"secret_id": "secret_id", "project": "project"},
    "google_pubsub_topic": {"name": "topic", "project": "project"},
    "google_service_account": {"name": "service_account_id"},
}


# What deleting takes everything inside with it, and the value in the
# before state that makes its delete leave the inside alone: a project
# abandoned rather than deleted, a service left on. A bucket's scope names
# no project, so a deleted project may hold any grant and is refused
# whatever its ID.
CONTAINERS = {
    "google_project": ("deletion_policy", "ABANDON"),
    "google_project_service": ("disable_on_destroy", False),
}


# What moving to another parent takes out from under the grants the old
# parent's IAM gave everything inside, by type, and the fields that name
# the parent.
MOVABLE = {
    "google_project": ("folder_id", "org_id"),
    "google_folder": ("parent",),
}


# The IAM resources grants() reads a grant from.
IAM_ENTRY = re.compile(r"_iam_(?:member|binding|policy)$")

CUSTOM_ROLES = ("google_project_iam_custom_role", "google_organization_iam_custom_role")

# The check reads no deny rule, so it can't prove a new or changed one
# spares the account; deleting one only widens access.
DENY_POLICIES = ("google_iam_deny_policy",)

# A principal is eligible for what the union of the boundaries bound to it
# allows, so deleting one boundary, or the binding that applies it, can
# narrow that union as surely as adding one can.
BOUNDARIES = (
    "google_iam_principal_access_boundary_policy",
    "google_iam_projects_policy_binding",
    "google_iam_folders_policy_binding",
    "google_iam_organizations_policy_binding",
)

# A grant to a group reaches the account only while it is a member. An
# update can give a membership an expiry, or narrow its roles, in place, and
# a delete ends it, while the group's grant stays listed. Nothing in a plan
# shows which groups, nested ones included, hold the account, so every
# update or delete counts; a create only adds a member.
GROUP_MEMBERSHIPS = ("google_cloud_identity_group_membership", "google_cloud_identity_group")


def weakened_identity(plan, account):
    """The addresses of changes that leave account's grants in place but stop
    IAM honouring them: deleting or disabling the account itself, disabling a
    custom role, deleting it or dropping its permissions, creating or
    changing a deny policy, any write to a principal access boundary or its
    binding, or updating or deleting a Cloud Identity group or membership.
    An unknown value that decides one counts."""
    found = []
    for rc in plan.get("resource_changes", []):
        kind = rc.get("type") or rc["address"].rsplit(".", 2)[-2].split("[")[0]
        change = rc.get("change") or {}
        actions = change.get("actions") or []
        before = change.get("before") if isinstance(change.get("before"), dict) else {}
        after = change.get("after") if isinstance(change.get("after"), dict) else {}
        unknown = change.get("after_unknown") if isinstance(change.get("after_unknown"), dict) else {}
        address = rc.get("previous_address") or rc["address"]
        if kind == "google_service_account" and account in (before.get("email"), after.get("email")):
            if "delete" in actions or after.get("disabled") is True or unknown.get("disabled"):
                found.append(address)
        elif kind in DENY_POLICIES and ("create" in actions or "update" in actions):
            found.append(address)
        elif kind in BOUNDARIES and actions not in (["no-op"], ["read"]):
            found.append(address)
        elif kind in GROUP_MEMBERSHIPS and actions not in (["no-op"], ["read"], ["create"]):
            found.append(address)
        elif kind in CUSTOM_ROLES and actions not in (["no-op"], ["read"], ["create"]):
            if "delete" in actions or after.get("stage") == "DISABLED" or after.get("deleted") is True \
                    or unknown.get("stage") or unknown.get("permissions") or unknown.get("deleted") \
                    or set(before.get("permissions") or ()) - set(after.get("permissions") or ()):
                found.append(address)
    return sorted(set(found))


# What a change outside the queue's module may do during the handoff. A
# forget changes nothing in the cloud; analyse() follows the grants it
# detaches.
QUIET_ACTIONS = {"no-op", "read", "forget"}


def known_actions(actions):
    """Whether actions is the non-empty list of action names a plan writes
    for a resource change. An empty or missing list says nothing about what
    the apply does there."""
    return isinstance(actions, list) and bool(actions) and all(isinstance(a, str) for a in actions)


# The resources and module calls this module declares, by the first part of
# their address. With --module=. the root is the queue's module, but it can
# declare more beside it, so only these addresses are the module's own.
ROOT_OWN = frozenset({
    "google_cloud_run_v2_service_iam_member.reenqueue-calls-receiver",
    "google_cloud_scheduler_job.cron",
    "google_monitoring_alert_policy.dead_letter_queue",
    "google_project_service_identity.pubsub",
    "google_pubsub_subscription.global-this",
    "google_pubsub_topic.global-object-change-notifications",
    "google_pubsub_topic_iam_binding.global-gcs-publishes-to-topic",
    "google_service_account.change-trigger",
    "google_service_account.cron-trigger",
    "google_service_account.dispatcher",
    "google_service_account.receiver",
    "google_service_account.reenqueue",
    "google_service_account_iam_binding.allow-pubsub-to-mint-tokens",
    "google_storage_bucket.global-workqueue",
    "google_storage_bucket_iam_member.dlq-operators",
    "google_storage_bucket_iam_member.queue-readers",
    "google_storage_bucket_iam_member.queue-writers",
    "google_storage_notification.global-lease-release-notifications",
    "google_storage_notification.global-object-change-notifications",
    "google_tags_location_tag_binding.global_workqueue_bucket",
    "google_tags_tag_binding.global_object_change_topic",
    "google_tags_tag_binding.global_subscription",
    "random_string.bucket_suffix",
    "random_string.change-trigger",
    "random_string.cron-trigger",
    "random_string.dispatcher",
    "random_string.receiver",
    "random_string.reenqueue",
    "module.change-trigger-calls-dispatcher",
    "module.cron-trigger-calls-dispatcher",
    "module.dispatcher-calls-error-broker",
    "module.dispatcher-calls-target",
    "module.dispatcher-service",
    "module.receiver-service",
    "module.reconciler",
    "module.reconciler-job",
    "module.reconciler-publishes-traces",
    "module.reenqueue",
    "module.workqueue-sharded",
})


def root_owned(address):
    """Whether address, in a plan of this module as the root, is one of the
    module's own resources or inside one of its module calls."""
    parts = address.split(".")
    if len(parts) < 2:
        return False
    return re.sub(r"\[[^\]]*\]$", "", parts[0] + "." + parts[1]) in ROOT_OWN


def writes_outside(plan, module):
    """The addresses of changes outside module that create, update or delete
    anything. A provider operation can disable or narrow the account in ways
    no grant shows (google_project_default_service_accounts disables the
    project's default accounts on create), so the handoff plan may write
    only module's own resources. When module is "." the root is the queue's
    module, and only what ROOT_OWN names is inside it."""
    found = []
    for rc in plan.get("resource_changes", []):
        address = rc.get("address") or ""
        actions = (rc.get("change") or {}).get("actions")
        inside = root_owned(address) if module == "." else address.startswith(module + ".")
        if not inside and not (known_actions(actions) and set(actions) <= QUIET_ACTIONS):
            found.append(rc.get("previous_address") or address)
    return sorted(set(found))


# Plan fields that run something at apply without a resource change to show
# for it: an action a lifecycle trigger invokes (an after_create on the
# account, say, which -target keeps), and changes or actions deferred to a
# later round.
UNSHOWN = ("action_invocations", "deferred_action_invocations", "deferred_changes")


def unshown_problems(plan):
    """Why the plan does more at apply than its resource changes show, if it
    does: neither check reads what an action does."""
    return [f"the plan has {len(plan[field]) if isinstance(plan[field], list) else 'some'} {field}: an action "
            "runs a provider operation no resource change shows; plan without it, or apply it separately"
            for field in UNSHOWN if plan.get(field)]


def account_step_problems(plan, module):
    """Why a saved targeted plan does more than create module's dispatcher
    account, if it does. -target also plans every resource the account
    depends on, a module call's depends_on included, so the targeted apply can
    write a pending change elsewhere, such as a
    google_project_default_service_accounts create that disables the account
    the reconciler runs as, before the handoff's own plan is checked. The
    account's ID suffix, module's random_string.dispatcher[0], is the one
    other resource it may create: the account reads it, so -target always
    plans it, and it writes nothing outside terraform state."""
    problems = unshown_problems(plan)
    if plan.get("errored"):
        problems.append("the plan errored")
    prefix = "" if module == "." else module + "."
    account = prefix + "google_service_account.dispatcher[0]"
    suffix = prefix + "random_string.dispatcher[0]"
    found = None
    for rc in plan.get("resource_changes", []):
        address = rc.get("address") or ""
        change = rc.get("change") or {}
        actions = change.get("actions")
        if not known_actions(actions):
            problems.append(f"{address or 'a resource change'} has no known action list; step 1's plan must say "
                            "what it does to every address")
            continue
        # Step 1 creates; it moves, imports and forgets nothing, the account
        # and its suffix included, so state at every other address stays as
        # the handoff's plan in step 3 will read it.
        previous = rc.get("previous_address")
        if previous and previous != address:
            problems.append(f"moves {previous} to {address}: apply that move separately, before the handoff, "
                            "then plan step 1 again")
            continue
        if change.get("importing") is not None:
            problems.append(f"imports {address}: apply that import separately, before the handoff, then plan "
                            "step 1 again")
            continue
        if "forget" in actions:
            problems.append(f"forgets {address}: step 1 forgets nothing")
            continue
        if address == account:
            found = actions
            if actions not in (["create"], ["no-op"]):
                problems.append(f"the plan {'/'.join(actions or ['?'])}s {account}; step 1 only creates it")
        elif address == suffix and rc.get("type") == "random_string" and actions in (["create"], ["no-op"]):
            continue
        elif not set(actions) <= {"no-op", "read"}:
            problems.append(f"writes {address}: apply that change separately, before the handoff, then plan "
                            "step 1 again")
    if found is None:
        problems.append(f"the plan has no {account}: wrong --module, or the plan is not "
                        f"-target={shlex.quote(account)}")
    return problems


def deleted_containers(plan):
    """The addresses of changes that delete, alone or to replace it, a
    project or an enabled service, either of which can hold the handoff's
    queue, dispatcher and target while their own entries plan no change."""
    found = []
    for rc in plan.get("resource_changes", []):
        kind = rc.get("type") or rc["address"].rsplit(".", 2)[-2].split("[")[0]
        change = rc.get("change") or {}
        if kind not in CONTAINERS or "delete" not in (change.get("actions") or []):
            continue
        field, harmless = CONTAINERS[kind]
        before = change.get("before")
        if isinstance(before, dict) and before.get(field) == harmless:
            continue
        found.append(rc.get("previous_address") or rc["address"])
    return sorted(set(found))


def moved_containers(plan):
    """The addresses of changes that move an existing project or folder to
    another parent, or leave its parent unknown at plan. Nothing is deleted,
    but the grants the old parent's IAM gave everything inside stop applying,
    and the account may reach the queue, the dispatcher or the reconciler's
    inputs through one."""
    found = []
    for rc in plan.get("resource_changes", []):
        kind = rc.get("type") or rc["address"].rsplit(".", 2)[-2].split("[")[0]
        change = rc.get("change") or {}
        actions = change.get("actions") or []
        if kind not in MOVABLE or rc.get("mode", "managed") != "managed" or actions == ["delete"] \
                or "update" not in actions and not {"create", "delete"} <= set(actions):
            continue
        before = change.get("before") if isinstance(change.get("before"), dict) else {}
        after = change.get("after") if isinstance(change.get("after"), dict) else {}
        unknown = change.get("after_unknown") if isinstance(change.get("after_unknown"), dict) else {}
        if any(unknown.get(f) or before.get(f) != after.get(f) for f in MOVABLE[kind]):
            found.append(rc.get("previous_address") or rc["address"])
    return sorted(set(found))


def holds(target, scope):
    """Whether deleting the resource at target may delete a grant at scope:
    the same resource, or its parent, such as a dataset over a table grant.
    Every field target names must be in scope with the same value, except a
    project or location that may_be_same would let differ."""
    t, s = dict(target), dict(scope)
    if not set(t) - {"project", "location"}:
        return False
    for key, v in t.items():
        if key not in s or s[key] == v:
            if key in ("project", "location") or key in s:
                continue
            return False
        if key == "project" and str(v).isdigit() != str(s[key]).isdigit():
            continue
        return False
    return True


def deleted_targets(plan, account, detached=frozenset()):
    """The addresses of changes that delete, alone or to replace it, a
    resource a grant of account is on: a forgotten one in detached, or one
    the plan's IAM entries hold. A replaced queue bucket takes the detached
    writer grant, and its objects, with it."""
    member = f"serviceAccount:{account}"
    scopes = {scope for scope, _, _ in detached}
    for rc in plan.get("resource_changes", []):
        change = rc.get("change") or {}
        for side, unknown in (("before", None), ("after", change.get("after_unknown"))):
            try:
                scopes |= {scope for scope, _, _ in grants(change.get(side), unknown, member)}
            except Unresolved:
                pass
    found = []
    for rc in plan.get("resource_changes", []):
        kind = rc.get("type") or rc["address"].rsplit(".", 2)[-2].split("[")[0]
        fields = GRANT_TARGETS.get(kind)
        change = rc.get("change") or {}
        if rc.get("mode", "managed") != "managed" or "delete" not in (change.get("actions") or []):
            continue
        if not fields:
            # IAM entries are analysed as grants, deleted_containers names
            # projects and services, weakened_identity names boundaries, and
            # deleting a deny policy only widens access. A custom role is no
            # grant: its delete is refused here.
            if scopes and not IAM_ENTRY.search(kind) and kind not in CONTAINERS \
                    and kind not in DENY_POLICIES and kind not in BOUNDARIES:
                found.append(rc.get("previous_address") or rc["address"])
            continue
        if not isinstance(change.get("before"), dict):
            found.append(rc.get("previous_address") or rc["address"])
            continue
        try:
            target = scope_of({to: change["before"][frm] for frm, to in fields.items()
                               if isinstance(change["before"].get(frm), str)})
        except Unresolved:
            found.append(rc.get("previous_address") or rc["address"])
            continue
        if target and any(holds(target, s) for s in scopes):
            found.append(rc.get("previous_address") or rc["address"])
    return sorted(set(found))


def revocations(plan, account, in_state=False):
    """Addresses of the changes that revoke a grant of account, sorted. With
    in_state, a change a moved block carries forward is named by the address
    state still holds it at, which is the one terraform state rm takes."""
    revoked, _, _ = analyse(plan, account)
    if in_state:
        return sorted(revoked)
    by_state = {rc.get("previous_address") or rc["address"]: rc["address"] for rc in plan.get("resource_changes", [])}
    return sorted(by_state.get(a, a) for a in revoked)


def write_record(path, account, module, dispatcher, grants_):
    """Write the detached grants to path, for --detached on later runs."""
    record = {"account": account, "module": module, "dispatcher": dispatcher, "grants": [
        {"scope": [list(kv) for kv in scope], "role": role, "condition": condition}
        for scope, role, condition in sorted(grants_, key=lambda g: (g[0], g[1], g[2] or ""))]}
    # The record may be the only copy of grants already forgotten, so it is
    # replaced whole or not at all: a write that fails partway leaves it as it
    # was.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".record-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(record, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def read_record(path, account, module, dispatcher):
    """The detached grants a --record run wrote to path for account and
    module's handoff to dispatcher. Raises ValueError for any other record."""
    with open(path) as f:
        record = json.load(f)
    if not isinstance(record, dict) or record.get("account") != account or record.get("module") != module:
        raise ValueError(f"{path} is not a record for {account} in {module}")
    if record.get("dispatcher") != dispatcher:
        # An earlier attempt's account was another, so its record lists the
        # grants of entries that attempt forgot, not this one's.
        raise ValueError(f"{path} records a handoff to {record.get('dispatcher')!r}, not to {dispatcher}: "
                         "it is another attempt's record")
    found = set()
    entries = record.get("grants")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path} lists no grant")
    for g in entries:
        scope = g.get("scope") if isinstance(g, dict) else None
        if (not isinstance(scope, list) or not scope or not isinstance(g.get("role"), str)
                or not all(isinstance(kv, list) and len(kv) == 2 and all(isinstance(x, str) for x in kv)
                           for kv in scope)
                or not (g.get("condition") is None or isinstance(g.get("condition"), str))):
            raise ValueError(f"{path} holds a grant that does not parse: {g!r}")
        found.add((tuple(sorted(tuple(kv) for kv in scope)), g["role"], g.get("condition")))
    return found


def service_account(rc, side):
    template = ((rc.get("change") or {}).get(side) or {}).get("template") or [{}]
    return template[0].get("service_account") if isinstance(template[0], dict) else None


def account_unknown(rc):
    template = (rc.get("change") or {}).get("after_unknown", {}).get("template")
    if template is True:
        return True
    return isinstance(template, list) and bool(template) and isinstance(template[0], dict) and template[0].get("service_account") is True


def dispatcher_email(plan, module):
    """The email of module's dispatcher account as the plan knows it: from
    state when the account exists, else from the planned values, if known."""
    prefix = "" if module == "." else module + "."
    address = prefix + "google_service_account.dispatcher[0]"
    entry = next((rc for rc in plan.get("resource_changes", []) if rc.get("address") == address), None)
    change = (entry or {}).get("change") or {}
    exists = change.get("actions") in (["no-op"], ["update"])
    email = (change.get("before") if exists else change.get("after") or {}) or {}
    return email.get("email") if isinstance(email, dict) else None


def opt_in_problems(plan, account, module):
    """Why the plan is not module's dispatcher opt-in for account, if it is
    not."""
    problems = []
    if plan.get("complete") is not True or plan.get("errored"):
        problems.append("the plan is incomplete or errored (planned with -target?); plan the whole configuration")
    prefix = "" if module == "." else module + "."
    services = re.compile("^" + re.escape(prefix) + r'module\.(reconciler|dispatcher-service)\[0\]\.module\.this\.'
                          r'google_cloud_run_v2_service\.this\[("[^"]+")\]$')
    found = {"reconciler": {}, "dispatcher-service": {}}
    gone = set()
    for rc in plan.get("resource_changes", []):
        match = services.match(rc.get("address", ""))
        actions = (rc.get("change") or {}).get("actions") or []
        if match and match.group(1) == "dispatcher-service" and "delete" in actions:
            # The service holds the traffic pin on the revision that still
            # runs as the shared account. Deleting it, alone or to replace it
            # (-replace, or a removed region), drops the pin and serves the new
            # revision before the probe has tried it.
            gone.add(match.group(2))
            problems.append(f"{rc['address']} is {'replaced' if 'create' in actions else 'deleted'}: the "
                            "handoff keeps every dispatcher service and its traffic pin; plan without -replace "
                            "and keep every region")
        elif match and actions != ["delete"]:
            found[match.group(1)][match.group(2)] = rc
    if not found["reconciler"]:
        problems.append(f"no reconciler service under {module}: wrong --module, or the plan leaves the queue out")
    for region, rc in sorted(found["reconciler"].items()):
        if service_account(rc, "after") != account:
            problems.append(f"{rc['address']} runs as {service_account(rc, 'after')!r}, not {account}: wrong --account?")
    dispatcher_account = prefix + "google_service_account.dispatcher[0]"
    entry = next((rc for rc in plan.get("resource_changes", []) if rc.get("address") == dispatcher_account), None)
    actions = (entry.get("change") or {}).get("actions") if entry else None
    # A partial apply can save the created account and leave some regions on
    # the shared one, so a retry plans the account as a no-op (or an update)
    # and some dispatchers as already moved.
    creates = actions == ["create"]
    exists = actions in (["no-op"], ["update"])
    if entry is None:
        problems.append(f"the plan has no {dispatcher_account} for the dispatcher to move to")
    elif not (creates or exists):
        problems.append(f"the plan {'/'.join(actions or ['?'])}s {dispatcher_account}; it must create it or keep it")
    # A real plan learns a new account's email at apply, so nothing in it shows
    # that a dispatcher whose account is unknown runs as this account rather
    # than another the plan creates. Such a plan is refused: the README has the
    # account created first, so the opt-in's plan reads its email from state.
    # A mocked plan may already know a new account's email.
    email = dispatcher_email(plan, module)
    if exists and not email:
        problems.append(f"{dispatcher_account} exists but its email is not in the plan")
    for region in sorted(found["reconciler"]):
        rc = found["dispatcher-service"].get(region)
        if region in gone:
            continue
        if rc is None:
            problems.append(f"no dispatcher service under {module} for {region}")
            continue
        if not (creates or exists):
            continue
        before = service_account(rc, "before")
        if account_unknown(rc) and not email:
            problems.append(f"{rc['address']} runs as an account unknown until apply, and {dispatcher_account}'s "
                            f"email is not in the plan either, so nothing shows they are the same account: create "
                            f"it first with the README's step 1, which plans -target={shlex.quote(dispatcher_account)} "
                            "into a private directory, checks that plan with --create-account and applies it; then "
                            "plan again")
            continue
        moved = email and service_account(rc, "after") == email
        if not moved:
            problems.append(f"{rc['address']} does not move to {dispatcher_account}")
        elif before != account and not (exists and before == email):
            problems.append(f"{rc['address']} runs as {before!r} now, neither {account} nor "
                            f"{dispatcher_account}, so this is not its handoff")
    return problems


def record_path_problem(record, detached_path):
    """Why the record paths can't be used, or "". There is one record per
    handoff, and it only grows: a link can stand in for another file, and a
    second file, or a fresh record written over the one a later plan must
    read, can leave out grants an earlier run told the operator to forget."""
    for path in (record, detached_path):
        if path and os.path.islink(path):
            return f"{path} is a link: name the record file itself"
        # A hard link keeps the record's old content on the old inode once the
        # record is replaced, so either name could later be handed over as
        # the record.
        if path and os.path.exists(path) and os.stat(path).st_nlink > 1:
            return f"{path} has {os.stat(path).st_nlink} hard links: keep the record as one file at one path"
    if record and detached_path and os.path.realpath(record) != os.path.realpath(detached_path):
        return (f"--record={record} and --detached={detached_path} name different files: pass the one record "
                "for both, so it keeps every grant already forgotten")
    if record and not detached_path and os.path.lexists(record):
        return (f"{record} exists, and writing a fresh record over it would drop the grants it holds: pass it "
                "with --detached as well, or, if no entry has been forgotten yet, remove it first")
    return ""


def main(argv, stdin):
    account, module, record, detached_path, create_account = "", "", "", "", False
    for arg in argv:
        if arg == "--create-account":
            create_account = True
        elif arg.startswith("--account="):
            account = arg[len("--account="):]
        elif arg.startswith("--module="):
            module = arg[len("--module="):]
        elif arg.startswith("--record="):
            record = arg[len("--record="):]
        elif arg.startswith("--detached="):
            detached_path = arg[len("--detached="):]
        else:
            print(f"unknown argument {arg!r}", file=sys.stderr)
            return 2
    if create_account:
        if not module or account or record or detached_path:
            print("usage: terraform show -json PLAN | check_dispatcher_handoff.py --create-account "
                  "--module=QUEUE_MODULE_ADDRESS", file=sys.stderr)
            return 2
        plan = json.load(stdin)
        if "resource_changes" not in plan:
            print("input has no resource_changes: pass `terraform show -json` of a saved plan", file=sys.stderr)
            return 2
        problems = account_step_problems(plan, module)
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            print("stop: apply nothing; step 1's plan may only create the dispatcher account", file=sys.stderr)
            return 3
        print("the plan creates only the dispatcher account: apply this saved plan, and no other")
        return 0
    if not account or not module:
        print("usage: terraform show -json PLAN | check_dispatcher_handoff.py "
              "--account=SHARED_EMAIL --module=QUEUE_MODULE_ADDRESS [--record=FILE] [--detached=FILE]\n"
              "       terraform show -json PLAN | check_dispatcher_handoff.py --create-account "
              "--module=QUEUE_MODULE_ADDRESS",
              file=sys.stderr)
        return 2
    if problem := record_path_problem(record, detached_path):
        print(f"stop: {problem}", file=sys.stderr)
        return 2
    plan = json.load(stdin)
    if "resource_changes" not in plan:
        print("input has no resource_changes: pass `terraform show -json` of a saved plan", file=sys.stderr)
        return 2
    problems = opt_in_problems(plan, account, module)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"stop: this is not {module}'s dispatcher opt-in for {account}", file=sys.stderr)
        return 4
    dispatcher = dispatcher_email(plan, module)
    detached = set()
    if detached_path:
        try:
            detached = read_record(detached_path, account, module, dispatcher)
        except (OSError, ValueError, AttributeError) as e:
            print(f"can't read the record of forgotten grants: {e}", file=sys.stderr)
            return 2
    revoked, unresolved, held = analyse(plan, account, detached)
    for address in unresolved:
        print(f"can't tell whether {address} keeps {account}'s grants: a field is unknown at plan or unreadable, "
              "or it removes a group, domain, special-group or principal-set member the account may belong to, "
              "or it writes an existing resource's binding or policy without keeping every member it lists",
              file=sys.stderr)
    allowed = handoff_pattern(module)
    outside = [a for a in sorted(revoked) if not allowed.match(a)]
    for address in outside:
        kinds = {authoritative(rc) for rc in plan["resource_changes"]
                 if (rc.get("previous_address") or rc["address"]) == address}
        if RECONCILER.search(address):
            what = "the reconciler service's grant"
        elif "access" in kinds:
            what = "a grant on the dataset, by writing its whole access list,"
        elif kinds - {None}:
            what = "a grant held at another address, by writing the whole member list of its role,"
        else:
            what = "a grant outside the dispatcher handoff"
        print(f"revokes {what} of {account}: {address}", file=sys.stderr)
    gone = deleted_targets(plan, account, detached)
    for address in gone:
        print(f"deletes or replaces {address}, which a grant of {account} is on: deleting it drops the "
              "grant, a forgotten one included, and the pinned dispatcher still needs it", file=sys.stderr)
    inside = deleted_containers(plan)
    for address in inside:
        print(f"deletes or replaces {address}, which can hold the queue, the dispatcher and its target: "
              "deleting it takes them and every grant on them with it", file=sys.stderr)
    moved = moved_containers(plan)
    for address in moved:
        print(f"moves {address} to another parent, or leaves its parent unknown: IAM stops inheriting the "
              f"old parent's grants, which {account} may reach the queue, the dispatcher or its inputs through; "
              "move it separately, before or after the handoff", file=sys.stderr)
    weakened = weakened_identity(plan, account)
    for address in weakened:
        print(f"disables, deletes or narrows {address}: {account}'s grants stay listed but IAM stops "
              "honouring them, for the pinned dispatcher too", file=sys.stderr)
    elsewhere = writes_outside(plan, module)
    for address in elsewhere:
        where = "this module's own resources" if module == "." else module
        print(f"writes {address}, outside {where}: the handoff plan writes only the queue's own resources; "
              "apply that change separately, before or after the handoff", file=sys.stderr)
    unshown = unshown_problems(plan)
    for problem in unshown:
        print(problem, file=sys.stderr)
    gone = gone or inside or moved or weakened or elsewhere or unshown
    if gone:
        print("stop: the handoff keeps every resource the account's grants are on; plan without -replace "
              "and keep them", file=sys.stderr)
        return 3
    if outside or unresolved:
        print(f"stop: forget nothing. Only {module}'s dispatcher entries are handed over; "
              "fix the plan so it revokes nothing else and every grant is known", file=sys.stderr)
        return 3
    for address in sorted(revoked):
        keepers = sorted(set().union(*(held.get(g, set()) for g in revoked[address])))
        if all(held.get(g) for g in revoked[address]):
            print(f"revokes a grant of {account}: {address}; step 7: keep the live grant, still held by "
                  + ", ".join(keepers), file=sys.stderr)
        else:
            print(f"revokes a grant of {account}: {address}; step 7: a candidate to remove by hand, once nothing "
                  "outside this plan uses it", file=sys.stderr)
    if revoked:
        # Once forgotten, an entry's grant is in no state, so the record is
        # the only thing that carries it into later plans: no record, no
        # forgetting.
        if not record:
            print("stop: pass --record=FILE, and forget nothing until a run has written it: once forgotten, "
                  "these grants are in no state, and only the record carries them into later plans",
                  file=sys.stderr)
            return 2
        if not detached_path and len(writers := queue_writers(revoked, module)) > 1:
            # Forgetting one of them and then losing the record would leave a
            # retry that looks like a first run, with a grant no record holds.
            print(f"stop: this plan revokes {len(writers)} queue-bucket writer entries of {account} ("
                  + ", ".join(writers) + "); the module adds the account once, so list it once in "
                  "additional_bucket_members and plan again; forget nothing until then", file=sys.stderr)
            return 2
        if not detached_path and (missing := first_run_gaps(revoked, module)):
            # A first opt-in revokes both, so a plan without one follows a run
            # that already forgot it, and only that run's record carries its
            # grant: a fresh record would leave it out.
            print(f"stop: this plan does not revoke {module}'s " + " or ".join(missing) + ", so an earlier "
                  "run already forgot it. Pass --detached=FILE, the record that run wrote, with --record "
                  "naming the same file; forget nothing until then", file=sys.stderr)
            return 2
        try:
            write_record(record, account, module, dispatcher, detached.union(*revoked.values()))
        except OSError as e:
            print(f"stop: can't write the record {record}: {e}; forget nothing until it is written",
                  file=sys.stderr)
            return 2
        print(f"recorded their grants in {record}: pass --detached={record} on every later plan "
              "until the cutover", file=sys.stderr)
        # The first-run entries go first, so a forget interrupted at any point
        # has removed one of them, and a retry without the record is refused.
        print("forget these entries without deleting them, in this order, then plan again:", file=sys.stderr)
        for address in forget_order(revoked, module):
            print("  terraform state rm " + shlex.quote(address), file=sys.stderr)
        return 1
    if not detached_path:
        print(f"stop: this plan revokes nothing, so {module}'s dispatcher entries are already forgotten, and "
              "their grants are live but in no state. Pass --detached=FILE, the record the run that listed "
              "them wrote, so a write that drops one is caught", file=sys.stderr)
        return 4
    print(f"no grant of {account} is revoked, the {len(detached)} forgotten ones included")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin))
