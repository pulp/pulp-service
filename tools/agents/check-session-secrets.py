#!/usr/bin/env python3
"""Fail if an RH agent session container can read a credential Secret.

The leak-proofing rewiring (2026-12-14 goal, PR 3) moved every credential
Secret mount into the secret-broker sidecar; the session container keeps only
the phase 2 pair (the nsec as a BUZZ_PRIVATE_KEY env value, and the MaaS key
as ANTHROPIC_API_KEY), both until the sprig-rh patch moves them behind the
broker too. This check reads the four agent deployments and fails when:

  - the container named "agent" mounts any volume backed by a Secret, or
  - any of its env values comes from a secretKeyRef outside the phase 2 pair,
    whatever its name or key.

It runs in CI on every deploy/buzz-agents change, so a future edit cannot
quietly mount a Secret back into the session container. The transcripts and
broker sidecars are out of scope: they hold credentials by design.
"""
import os
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
DEPLOYS = os.path.join(HERE, "..", "..", "deploy", "buzz-agents")
AGENTS = ["cos-rh", "auditor-rh", "pulpbot", "experiments-rh"]

# The phase 2 pair: env name -> (Secret name, key). Anything else fails.
PHASE_2 = {
    "BUZZ_PRIVATE_KEY": ("agent-{slug}", "nsec"),
    "ANTHROPIC_API_KEY": ("maas", "token"),
}


def session_container(doc):
    for c in doc["spec"]["template"]["spec"]["containers"]:
        if c["name"] == "agent":
            return c
    return None


def secret_volumes(doc):
    """volume name -> secretName for every volume backed by a Secret."""
    out = {}
    for v in doc["spec"]["template"]["spec"].get("volumes", []):
        if "secret" in v:
            out[v["name"]] = v["secret"]["secretName"]
    return out


def check(agent, path):
    problems = []
    with open(path) as f:
        doc = yaml.safe_load(f)

    agent_c = session_container(doc)
    if agent_c is None:
        return [f"{agent}: no container named 'agent'"]

    secrets = secret_volumes(doc)
    for m in agent_c.get("volumeMounts", []):
        if m["name"] in secrets:
            problems.append(
                f"{agent}: session container mounts Secret '{secrets[m['name']]}' "
                f"at {m['mountPath']} (volume {m['name']}); credentials belong in "
                "the secret-broker sidecar"
            )

    for e in agent_c.get("env", []):
        ref = (e.get("valueFrom") or {}).get("secretKeyRef")
        if not ref:
            continue
        allowed = PHASE_2.get(e["name"])
        if allowed is None:
            problems.append(
                f"{agent}: session env {e['name']} reads Secret "
                f"'{ref['name']}/{ref['key']}', outside the phase 2 pair"
            )
        else:
            want_name, want_key = allowed
            if want_name == "agent-{slug}":
                want_name = f"agent-{agent}"
            if ref["name"] != want_name or ref.get("key") != want_key:
                problems.append(
                    f"{agent}: session env {e['name']} reads "
                    f"'{ref['name']}/{ref.get('key')}', expected "
                    f"'{want_name}/{want_key}'"
                )

    # The pair itself must be there: dropping the nsec silently would leave a
    # pod that cannot sign in at all.
    names = {e["name"] for e in agent_c.get("env", [])}
    if "BUZZ_PRIVATE_KEY" not in names:
        problems.append(
            f"{agent}: session env has no BUZZ_PRIVATE_KEY; the pod cannot sign"
        )
    if "ANTHROPIC_API_KEY" not in names:
        problems.append(
            f"{agent}: session env has no ANTHROPIC_API_KEY; the pod cannot reach the gateway"
        )
    return problems


def main():
    problems = []
    for agent in AGENTS:
        path = os.path.join(DEPLOYS, f"{agent}-deployment.yaml")
        if not os.path.exists(path):
            problems.append(f"{agent}: deployment file missing: {path}")
            continue
        problems += check(agent, path)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        sys.exit(1)
    print(f"ok: {len(AGENTS)} session containers hold only the phase 2 pair")


if __name__ == "__main__":
    main()
