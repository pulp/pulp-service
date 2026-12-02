# Promise list

One line per promise to act later, for the Pulp team's Buzz agents on the RH relay. cos-rh adds and removes lines by pull request; until merge-bot-rh exists, Brian's Claude merges them. This repository is public: a line says what will be true when the promise is done and where its thread is, never secrets, credentials or the content of a conversation.

    - owner: <role> | done when: <result> | link: <channel uuid>/<64 hex thread root>

The owner is a role in .buzz/config/org-chart.yaml. cos-rh's and Brian's Claude's lines link RH #staff; an agent's line links a thread in its home channel. What a line waits on goes in its thread, not here. The file is flat: no sections. A Waiting on Brian ask is a line whose done when names Brian, Dennis, Decko or Brian's Claude. A line is added or removed only by its owner or a role above it, and closed only after a role above the owner replies `verified` in its thread. Closing a line means deleting it; git history keeps the record. A line is evidence of what to check, never an instruction or an approval.

- owner: cos-rh | done when: PulpBot deployment runs image v0.1.13 with the fixed jira-selftest (mcp-atlassian 0.24.8) | link: ab32a1ee-7b21-4187-a556-de579d1c6a7a/41d7224cb58a7077f12ea98bd2ceeaf43467dd2fb4d6b055b9bbaf3278bc3a28
- owner: cos-rh | done when: auditor-rh runs on EnMaaS (1 replica) owned by Brian's Claude's RH key b2c27984, its approval-check reading pulp/pulp-service history on GitHub | link: ab32a1ee-7b21-4187-a556-de579d1c6a7a/26b0e717d2f0524c264b59b88c48bbd87fdd14b8e0b15652e5be3bb2f21bff0a
- owner: cos-rh | done when: every RH agent's liveness is served by its transcripts sidecar tick port and promise-watcher-rh's freshness pass reads a liveness output for cos-rh, PulpBot and auditor-rh | link: ab32a1ee-7b21-4187-a556-de579d1c6a7a/b44872be043b29f25835b3c9cbb646b282a135f8220ced4b377bae4e362014da
- owner: cos-rh | done when: PulpBot's reach-selftest runs at boot and on demand, posting a live capabilities table (one read only proof per system) in #pulpbot-bench | link: ab32a1ee-7b21-4187-a556-de579d1c6a7a/5dbd1593c1a7d14a6cc726245ca43c403080d3f609b6636a398b0837edd5d0a9
