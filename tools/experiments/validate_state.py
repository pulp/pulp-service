#!/usr/bin/env python3
"""Validate experiments-rh state files (docs/experiments/*.yaml). Schema v1."""
import re
import sys
from datetime import date

import yaml

PHASES = {"1-proposal", "2-stage-soak", "3-stage-evaluation",
          "4-prod-rollout", "5-decision", "6-revision", "retired"}
VERDICTS = {None, "pass", "fail"}
EXIT_STATUSES = {"not-yet-met", "met", "failed"}
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def iso_ok(v):
    # PyYAML parses unquoted 2026-12-21 as datetime.date; accept both shapes.
    return isinstance(v, date) or (isinstance(v, str) and ISO.match(v))
HOST = re.compile(r"\b[a-z0-9.-]+\.(com|net|org|io|dev)\b", re.I)

ALLOWED = {
    "id", "label", "status", "phase", "ended_at", "phase_log", "probability",
    "probability_log", "revision", "revisions_cleared", "exit_criteria",
    "verdict", "decision_log", "evidence", "outcome", "provenance",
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
        for env, v in prob.items():
            if env not in {"stage", "prod"}:
                fail(path, f"probability.{env}", "only stage and prod", errors)
            if v is None and seeded:
                continue
            if not isinstance(v, (int, float)) or not 0 <= v <= 1:
                fail(path, f"probability.{env}", "must be a number in [0, 1]", errors)

    for i, e in enumerate(doc.get("probability_log") or []):
        if set(e) != {"env", "at", "value", "link"}:
            fail(path, f"probability_log[{i}]", "needs env, at, value, link", errors)
        if e.get("env") not in {"stage", "prod"}:
            fail(path, f"probability_log[{i}].env", "only stage and prod", errors)
        if not iso_ok(e.get("at")):
            fail(path, f"probability_log[{i}].at", "must be an ISO date", errors)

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
        if set(c) != {"metric", "rule", "status"}:
            fail(path, f"exit_criteria[{i}]", "needs metric, rule, status", errors)
        if c.get("status") not in EXIT_STATUSES:
            fail(path, f"exit_criteria[{i}].status", "not-yet-met, met or failed", errors)

    if doc.get("verdict") not in VERDICTS:
        fail(path, "verdict", "pass, fail or null", errors)
    if doc.get("status") == "finished" and doc.get("verdict") is None:
        fail(path, "verdict", "a finished experiment must have a verdict", errors)
    if doc.get("status") == "active" and doc.get("outcome") is not None:
        fail(path, "outcome", "outcome only when finished", errors)

    seen_at = None
    for i, d in enumerate(doc.get("decision_log") or []):
        if set(d) != {"at", "transition", "link"}:
            fail(path, f"decision_log[{i}]", "needs at, transition, link", errors)
            continue
        if not iso_ok(d["at"]):
            fail(path, f"decision_log[{i}].at", "must be an ISO date", errors)
        elif seen_at and d["at"] < seen_at:
            fail(path, f"decision_log[{i}]", "not chronological", errors)
        else:
            seen_at = d["at"]

    for i, link in enumerate(doc.get("evidence") or []):
        if not isinstance(link, str):
            fail(path, f"evidence[{i}]", "links only", errors)

    # thin list privacy lint: values must not carry hostnames or prose
    blob = yaml.safe_dump(doc)
    for m in HOST.finditer(blob):
        host = m.group(0)
        if not any(h in host for h in ("github.com", "gitlab.cee.redhat.com",
                                       "issues.redhat.com", "pulp.plan.io",
                                       "redhat.atlassian.net",
                                       "hosted-pulp.pages.redhat.com")):
            fail(path, "values", f"hostname-like value {host!r} outside the "
                                 f"known evidence hosts, check for a leak", errors)
    for field in ("id", "label", "provenance", "outcome"):
        v = doc.get(field)
        if not isinstance(v, str):
            continue
        if field == "label":
            if len(v) > 120:
                fail(path, "label", "over 120 chars, labels stay short, thin list only", errors)
        elif field in ("outcome", "provenance"):
            # thin list fields: one line, bounded, never prose-heavy.
            if "\n" in v or len(v) > 200:
                fail(path, field, "one line, at most 200 chars", errors)
        elif re.search(r"\b\w+\s+\w+\s+\w+\s+\w+\b", v):
            fail(path, field, "looks like prose, thin list only", errors)


def main(paths):
    errors = []
    if not paths:
        print("no state files to validate")
        return 0
    for p in paths:
        with open(p) as fh:
            try:
                doc = yaml.safe_load(fh)
            except yaml.YAMLError as exc:
                fail(p, "yaml", str(exc), errors)
                continue
        if not isinstance(doc, dict):
            fail(p, "root", "must be a mapping", errors)
            continue
        check(p, doc, errors)
    for e in errors:
        print("FAIL", e)
    print(f"{len(paths)} file(s), {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
