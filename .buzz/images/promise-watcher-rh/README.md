# promise-watcher-rh

The RH org's promise automation, copied from Personal's promise-watcher (bmbouter/cluster `images/promise-watcher`)
for RH parity phase C. The code is copied; nothing is shared with Personal at runtime.

What it does, by code and with no model:

- Reads `.buzz/staff/promises.md`, `.buzz/config/org-chart.yaml`, `.buzz/config/freshness.yaml` and every
  `.buzz/agents/<slug>/agent.yaml` from pulp/pulp-service main through the GitHub API, polling (no webhooks).
- Resolves `blocked:` refs (`promise`, `pr pulp/pulp-service#<n>`, `github`, `until`) and posts `unblocked:` in the
  promise's thread. `decision` refs are refused: RH has no board.
- Checks `| check: pr pulp/pulp-service#<n> merged` and `| check: file pulp/pulp-service <path> contains|lacks <text>`
  and posts `verified` when one holds.
- Waits (`wait: <ref> | then: ...`, where a ref may also be `ci pulp/pulp-service <sha>`, read from GitHub statuses
  and check runs) get `woke:`. Asks (`Waiting on <name>: ...`) get a `reminder:` at 4 h (Dennis and Decko: 24 h) and
  an `escalated:` up the org chart at 24 h, never to a person. Nothing posts to or mentions Brian.
- Outputs declared in freshness.yaml or an agent.yaml `outputs:` get `stale:` and `fresh:` posts.
- Serves each owner's wakes at `GET /wakes/<role>.json` on the Service `promise-watcher-rh:8080`, for the heartbeat
  gate's promise-check in agent-base. Only Buzz agent pods may connect (the NetworkPolicy).

Its posts carry event ids and refs only. pulp/pulp-service is public, so nothing here writes message content to the
repo.

Credentials: its own Buzz key and owner tag from the vault-secret `agent-promise-watcher-rh`
(app-interface/pulp/stage/agents/agent-promise-watcher-rh, keys `nsec` and `auth-tag`), and the shared
hosted-pulp-bot GitHub token from `github-cos-rh`, mounted read only. It never writes to GitHub.

Run the tests: `python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests`.
Release: tag `promise-watcher-rh-v<x.y.z>`, then pin the digest the build prints in
`deploy/buzz-agents/promise-watcher-rh-deployment.yaml` before raising replicas.
