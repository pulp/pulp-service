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
  an `escalated:` up the org chart at 24 h, never to a person. Nothing posts to or mentions Brian, and a promise
  line owned by a person (Brian, Dennis, Decko) is invalid: the watcher leaves it alone and never mentions them for it.
- Outputs declared in freshness.yaml or an agent.yaml `outputs:` get `stale:` and `fresh:` posts.
- Serves each owner's wakes at `GET /wakes/<role>.json` on the Service `promise-watcher-rh:8080`, for the heartbeat
  gate's promise-check in agent-base. The namespace admits every pod in it, so there is no /hook (a POST gets 405).

Its posts and wakes carry event ids and refs, plus a wait's own `then:` step shown back to its owner. Nothing
here writes to the repository, and pulp/pulp-service is public, so no message content belongs in it.

Credentials: only its own Buzz key and owner tag, from the vault-secret `agent-promise-watcher-rh`
(app-interface/pulp/stage/agents/agent-promise-watcher-rh, keys `nsec` and `auth-tag`). It holds no GitHub credential:
pulp/pulp-service is public, so files come from raw.githubusercontent.com and API reads (PR state, CI) are anonymous
and conditional (ETag), with a full pass every 30 minutes. It never writes to GitHub.

Run the tests: `python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests`.
Release: tag `promise-watcher-rh-v<x.y.z>`, then pin the digest the build prints in
`deploy/buzz-agents/promise-watcher-rh-deployment.yaml` before raising replicas.
