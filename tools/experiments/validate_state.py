#!/usr/bin/env python3
"""Validate experiments-rh state files (docs/experiments/*.yaml). Schema v1."""
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime

import yaml

PHASES = {"1-proposal", "2-stage-soak", "3-stage-evaluation",
          "4-prod-rollout", "5-decision", "6-revision", "retired"}
VERDICTS = {None, "pass", "fail"}
EXIT_STATUSES = {"not-yet-met", "met", "failed"}
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Provenance is a fixed token plus its date, never free text: no system
# names, scopes or notes. The richer story lives in the internal site repo.
PROVENANCE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)* \d{4}-\d{2}-\d{2}$")


def iso_ok(v):
    # PyYAML parses unquoted 2026-12-21 as datetime.date; accept both shapes.
    # A full timestamp (datetime) is not a date, and a quoted string must parse
    # as a real calendar date, not merely look like one.
    if isinstance(v, datetime):
        return False
    if isinstance(v, date):
        return True
    if isinstance(v, str) and ISO.match(v):
        try:
            date.fromisoformat(v)
            return True
        except ValueError:
            return False
    return False


def norm(v):
    # Canonical form for comparisons: dates become ISO strings so a
    # quoted/unquoted difference never masks a real change.
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v


# Any dot-delimited hostname shape, any TLD, underscored hosts included, plus
# bare IPv4 literals: the allowlist decides, not the regex.
HOST = re.compile(r"\b[a-z0-9_][a-z0-9_.-]*\.[a-z]{2,}\b", re.I)
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# IPv6 in compressed form (the :: marker never appears in a timestamp or a
# URL scheme) or full form with four or more groups, so hh:mm:ss times are
# never false-positived.
IPV6 = re.compile(r"::|(?:[0-9A-Fa-f]{1,4}:){4,7}(?:[0-9A-Fa-f]{1,4}|:)",
                  re.I)
ALLOWED_HOSTS = {"github.com", "gitlab.cee.redhat.com", "issues.redhat.com",
                 "pulp.plan.io", "redhat.atlassian.net",
                 "hosted-pulp.pages.redhat.com"}


def host_allowed(h):
    # Exact host or a direct subdomain only. Substring matching would let
    # github.com.evil.example.com through, and arbitrary-depth subdomains
    # would hand out a.b.github.com to anyone who owns one. Underscored
    # hosts are never evidence hosts.
    h = h.lower()
    if "_" in h:
        return False
    if h in ALLOWED_HOSTS:
        return True
    first, _, rest = h.partition(".")
    return bool(first) and rest in ALLOWED_HOSTS

ALLOWED = {
    "id", "label", "status", "phase", "ended_at", "phase_log", "probability",
    "probability_log", "revision", "revisions_cleared", "exit_criteria",
    "verdict", "decision_log", "evidence", "provenance",
}


def fail(path, field, why, errors):
    errors.append(f"{path}: {field}: {why}")


def check(path, doc, errors):
    # A seeded-from-jira entry predates the framework: its probabilities and
    # revision are unknown and null. Only provenance earns that leniency.
    seeded = (isinstance(doc.get("provenance"), str)
              and doc["provenance"].startswith("seeded-from-jira"))
    unknown = set(doc) - ALLOWED
    if unknown:
        fail(path, ",".join(sorted(unknown)), "field outside schema v1", errors)
    if not isinstance(doc.get("id"), str) or not doc["id"]:
        fail(path, "id", "must be a non-empty string", errors)
    if not isinstance(doc.get("label"), str) or not doc["label"]:
        fail(path, "label", "must be a non-empty string", errors)
    if len(doc.get("label", "")) > 120:
        fail(path, "label", "over 120 chars, labels stay short", errors)
    if doc.get("status") not in {"active", "finished"}:
        fail(path, "status", "must be active or finished", errors)
    if doc.get("status") == "finished" and not iso_ok(doc.get("ended_at")):
        fail(path, "ended_at", "a finished experiment must carry its end date", errors)
    if doc.get("status") == "active" and doc.get("ended_at") is not None:
        fail(path, "ended_at", "ended_at only when finished", errors)
    if doc.get("phase") not in PHASES:
        fail(path, "phase", f"must be one of {sorted(PHASES)}", errors)

    log = doc.get("phase_log")
    if not isinstance(log, dict):
        fail(path, "phase_log", "must be a mapping", errors)
    else:
        for k, v in log.items():
            if k not in PHASES:
                fail(path, f"phase_log.{k}", "unknown phase key", errors)
            if not iso_ok(v):
                fail(path, f"phase_log.{k}", "must be an ISO date", errors)
        if log and doc.get("phase") not in log:
            fail(path, "phase", "current phase has no phase_log entry", errors)

    prob = doc.get("probability")
    if not isinstance(prob, dict):
        fail(path, "probability", "must be a mapping", errors)
    else:
        if set(prob) != {"stage", "prod"}:
            fail(path, "probability", "needs exactly stage and prod", errors)
        for env, v in prob.items():
            if env not in {"stage", "prod"}:
                fail(path, f"probability.{env}", "only stage and prod", errors)
            if v is None and seeded:
                continue
            # bool is an int subclass: true/false are not probabilities.
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                fail(path, f"probability.{env}", "must be a number in [0, 1]", errors)

    for i, e in enumerate(doc.get("probability_log") or []):
        if not isinstance(e, dict):
            fail(path, f"probability_log[{i}]", "entries must be mappings", errors)
            continue
        if set(e) != {"env", "at", "value", "link"}:
            fail(path, f"probability_log[{i}]", "needs env, at, value, link", errors)
        if e.get("env") not in {"stage", "prod"}:
            fail(path, f"probability_log[{i}].env", "only stage and prod", errors)
        if not iso_ok(e.get("at")):
            fail(path, f"probability_log[{i}].at", "must be an ISO date", errors)
        v = e.get("value")
        if v is None and seeded:
            pass
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            fail(path, f"probability_log[{i}].value", "must be a number in [0, 1]", errors)
        if "link" in e and not isinstance(e["link"], str):
            fail(path, f"probability_log[{i}].link", "a link string, thin list only", errors)

    if doc.get("revision") is None and seeded:
        pass
    elif not isinstance(doc.get("revision"), str) or not doc["revision"]:
        fail(path, "revision", "must be a non-empty string", errors)

    cleared = doc.get("revisions_cleared")
    if not isinstance(cleared, dict) or set(cleared) != {"carry", "enable_prod"}:
        fail(path, "revisions_cleared", "needs exactly carry and enable_prod", errors)
    elif not all(v is None or isinstance(v, str) for v in cleared.values()):
        fail(path, "revisions_cleared", "values are a sha string or null", errors)

    for i, c in enumerate(doc.get("exit_criteria") or []):
        if not isinstance(c, dict):
            fail(path, f"exit_criteria[{i}]", "entries must be mappings", errors)
            continue
        if set(c) != {"metric", "rule", "status"}:
            fail(path, f"exit_criteria[{i}]", "needs metric, rule, status", errors)
        if c.get("status") not in EXIT_STATUSES:
            fail(path, f"exit_criteria[{i}].status", "not-yet-met, met or failed", errors)
        metric, rule = c.get("metric"), c.get("rule")
        if not isinstance(metric, str) or not metric:
            fail(path, f"exit_criteria[{i}].metric", "metric name, non-empty string", errors)
        elif len(metric) > 120:
            fail(path, f"exit_criteria[{i}].metric", "over 120 chars, thin list only", errors)
        if isinstance(rule, str):
            if "\n" in rule or len(rule) > 200:
                fail(path, f"exit_criteria[{i}].rule",
                     "a threshold rule, one line, at most 200 chars, never metric values", errors)
        elif rule is not None:
            fail(path, f"exit_criteria[{i}].rule", "a threshold rule string", errors)

    if doc.get("verdict") not in VERDICTS:
        fail(path, "verdict", "pass, fail or null", errors)
    if doc.get("status") == "finished" and doc.get("verdict") is None:
        fail(path, "verdict", "a finished experiment must have a verdict", errors)
    if "outcome" in doc:
        fail(path, "outcome", "removed from schema v1: outcome prose lives in "
             "the internal site repo, never in this public repo", errors)
    prov = doc.get("provenance")
    if not isinstance(prov, str) or not PROVENANCE.match(prov):
        fail(path, "provenance", "a fixed token plus an ISO date, "
             "e.g. 'seeded-from-jira 2026-12-10', no notes or system names", errors)

    seen_at = None
    decision_log = doc.get("decision_log") or []
    for i, d in enumerate(decision_log):
        if not isinstance(d, dict):
            fail(path, f"decision_log[{i}]", "entries must be mappings", errors)
            continue
        if set(d) != {"at", "transition", "link"}:
            fail(path, f"decision_log[{i}]", "needs at, transition, link", errors)
            continue
        if not iso_ok(d["at"]):
            fail(path, f"decision_log[{i}].at", "must be an ISO date", errors)
        elif seen_at is not None and str(norm(d["at"])) < str(seen_at):
            fail(path, f"decision_log[{i}]", "not chronological", errors)
        else:
            seen_at = norm(d["at"])
        t = d.get("transition")
        if not isinstance(t, str) or not t:
            fail(path, f"decision_log[{i}].transition",
                 "a short transition note, thin list: entries are transitions and links only", errors)
        elif "\n" in t or len(t) > 200:
            fail(path, f"decision_log[{i}].transition", "one line, at most 200 chars", errors)
        if not isinstance(d["link"], str) or not d["link"]:
            # An empty string is a transition without its evidence link.
            fail(path, f"decision_log[{i}].link", "a non-empty link, thin list only", errors)
    # Every phase transition carries a decision log entry: at least one per
    # phase_log entry. An exact per-phase match is not mechanically possible
    # on free-text transition notes, so the count is the floor; the merging
    # approver reads the correspondence itself.
    if isinstance(log, dict) and len(log) > 0 and (not isinstance(decision_log, list)
                                                   or len(decision_log) < len(log)):
        fail(path, "decision_log",
             f"{len(log)} phase_log entries need at least as many decision_log entries", errors)

    for i, link in enumerate(doc.get("evidence") or []):
        if not isinstance(link, str):
            fail(path, f"evidence[{i}]", "links only", errors)

    # thin list privacy lint: values must not carry hostnames or prose.
    # Residual human check, not enforceable here: an observed metric value
    # inside an exit_criteria rule ("observed 0.83...") cannot be told apart
    # from the rule's own threshold, and short conversational transition notes
    # look like any other note. The merging approver reads those two fields.
    blob = yaml.safe_dump(doc)
    for rx in (HOST, IPV4, IPV6):
        for m in rx.finditer(blob):
            if not host_allowed(m.group(0)):
                fail(path, "values", f"hostname-like value {m.group(0)!r} outside the "
                                     f"known evidence hosts, check for a leak", errors)
    for field in ("id", "label"):
        v = doc.get(field)
        if not isinstance(v, str):
            continue
        if field == "label":
            if len(v) > 120:
                fail(path, "label", "over 120 chars, labels stay short, thin list only", errors)
        elif re.search(r"\b\w+\s+\w+\s+\w+\s+\w+\b", v):
            fail(path, field, "looks like prose, thin list only", errors)


def rev_resolves(rev):
    r = subprocess.run(["git", "cat-file", "-e", f"{rev}^{{commit}}"],
                       capture_output=True, text=True)
    return r.returncode == 0


def base_state_files(rev, errors):
    """State files as they stood at rev. None means the base tree itself
    could not be read, which is a fail-closed condition, not 'no files'."""
    r = subprocess.run(["git", "ls-tree", "-r", "--name-only", rev, "--",
                        "docs/experiments/"], capture_output=True, text=True)
    if r.returncode != 0:
        fail("docs/experiments", "base",
             "cannot list the base tree, append-only check fails closed", errors)
        return None
    return [p for p in r.stdout.splitlines() if p.endswith(".yaml")]


def load_git(rev, path, errors):
    """Load a state file as it stood at rev, or None if it did not exist there."""
    r = subprocess.run(["git", "show", f"{rev}:{path}"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return yaml.safe_load(r.stdout)
    except (yaml.YAMLError, ValueError) as exc:
        fail(path, "yaml@base", str(exc), errors)
        return None


def valid_entry(e, keys):
    # An entry that does not have exactly the schema's key set was never a
    # valid entry: on the pre-validator files it is a YAML flow-mapping
    # authoring accident (an unquoted comma splitting a transition note into
    # a spurious key), and the schema pass at head rejects its shape anyway.
    # Such an entry carries no append-only protection: protecting it would
    # deadlock the repair, since head cannot both keep the spurious key
    # (schema: exact key set) and drop it (append-only: unchanged entry).
    # Only base entries are filtered; head is still schema-checked in full.
    return isinstance(e, dict) and set(e) == keys


def check_append_only(base_rev, paths, errors):
    """Log fields are append-only: every entry that existed at base must
    still exist, unchanged, at head. Entries are compared in canonical form,
    so quoted versus unquoted dates are the same entry; anything else is a
    rewrite and fails here instead of silently re-writing history. Duplicates
    count: dropping one of two identical entries loses an entry. Cleared
    revisions only strengthen: a sha may appear, never disappear or change,
    so history cannot be un-cleared. Whole files are log fields too: deleting
    one erases its history, so a file present at base but gone at head fails
    here instead of passing unseen. A base entry whose shape the schema pass
    rejects was never a valid entry and carries no protection here, so an
    authoring accident merged before the validator existed can be repaired
    instead of deadlocking the file forever."""
    base_paths = base_state_files(base_rev, errors)
    if base_paths is None:
        return
    for p in base_paths:
        if not os.path.exists(p):
            fail(p, "file", "state files are never deleted or renamed, "
                            "deleting one is an append-only violation", errors)
    LOG_FIELDS = ("phase_log", "probability_log", "decision_log", "evidence")
    for p in paths:
        base = load_git(base_rev, p, errors)
        if not isinstance(base, dict):
            continue
        try:
            with open(p) as fh:
                head = yaml.safe_load(fh)
        except (OSError, yaml.YAMLError, ValueError) as exc:
            # Broken YAML at head is diagnosed by the schema pass; here it
            # must not abort the remaining append-only comparisons.
            fail(p, "head", f"unparseable at head, cannot compare: {exc}", errors)
            continue
        if not isinstance(head, dict):
            continue
        for field in LOG_FIELDS:
            b = norm(base.get(field) or [])
            h = norm(head.get(field) or [])
            if field == "probability_log":
                b = [e for e in b if valid_entry(e, {"env", "at", "value", "link"})]
            elif field == "decision_log":
                b = [e for e in b if valid_entry(e, {"at", "transition", "link"})]
            elif field == "evidence":
                b = [e for e in b if isinstance(e, str)]
            if isinstance(b, dict):
                if not isinstance(h, dict):
                    fail(p, field, "log fields are append-only, cannot change shape", errors)
                    continue
                for k, v in b.items():
                    if norm(h.get(k)) != v:
                        fail(p, field, f"{k}: log fields are append-only, "
                                        f"existing entries cannot change", errors)
            elif isinstance(b, list):
                # Counters, not sets: removing one of two identical entries
                # is a removal too.
                bcount = Counter(json.dumps(e, sort_keys=True) for e in b)
                hcount = Counter(json.dumps(e, sort_keys=True) for e in h)
                for gone, n in (bcount - hcount).items():
                    fail(p, field, f"log fields are append-only, {n} entry(ies) "
                                    f"changed or removed: {gone[:120]}", errors)
        bcleared, hcleared = base.get("revisions_cleared"), head.get("revisions_cleared")
        if isinstance(bcleared, dict) and isinstance(hcleared, dict):
            for k, v in bcleared.items():
                if isinstance(v, str) and (hcleared.get(k) is None or hcleared.get(k) != v):
                    fail(p, f"revisions_cleared.{k}",
                         "a cleared sha is never removed or replaced; "
                         "clearance can only be added, never taken back", errors)


def main(argv):
    base_rev = None
    paths = []
    it = iter(argv)
    for a in it:
        if a == "--append-only":
            base_rev = next(it, None)
            if base_rev is None:
                print("FAIL --append-only needs a base revision")
                return 1
        elif a == "--":
            continue
        else:
            paths.append(a)
    if base_rev is not None and not rev_resolves(base_rev):
        print(f"FAIL base revision {base_rev} does not resolve; "
              f"the append-only check fails closed rather than skip")
        return 1
    if not paths and base_rev is None:
        print("no state files to validate")
        return 0
    errors = []
    for p in paths:
        try:
            with open(p) as fh:
                doc = yaml.safe_load(fh)
        except FileNotFoundError:
            fail(p, "file", "named on the command line but missing; the workflow "
                            "glob and the working tree disagree", errors)
            continue
        except (yaml.YAMLError, ValueError) as exc:
            fail(p, "yaml", str(exc), errors)
            continue
        if not isinstance(doc, dict):
            fail(p, "root", "must be a mapping", errors)
            continue
        check(p, doc, errors)
    if base_rev is not None:
        # Runs even with zero head files: a PR that deletes every state file
        # has exactly zero paths, and that must fail, not pass by emptiness.
        check_append_only(base_rev, paths, errors)
    for e in errors:
        print("FAIL", e)
    print(f"{len(paths)} file(s), {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
