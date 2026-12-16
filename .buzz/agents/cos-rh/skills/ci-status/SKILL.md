---
name: ci-status
description: Recent GitHub Actions runs of the Buzz image builds (build-buzz-*) on pulp/hosted-agents. Use for CI and deploy questions and on each heartbeat.
---

`github-api` is on your PATH and reads the mounted GitHub token itself; never read the token.

```bash
github-api GET "/repos/pulp/hosted-agents/actions/runs?per_page=30" \
  | jq -r '.workflow_runs[] | select(.name|test("^Build buzz")) | "\(.name) #\(.run_number) id=\(.id) \(.status) \(.conclusion // "-") \(.head_branch) \(.created_at)"' \
  || echo "CI UNKNOWN: the GitHub query failed"
```

A `CI UNKNOWN` line means the query failed; report CI as unknown, never as passing. Status is `completed`/`in_progress`; conclusion is `success`, `failure`, `cancelled` or `-` while running. Image builds run on tags (`buzz-agent-<slug>-v*`), so the head branch is the tag.
