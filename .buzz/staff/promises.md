# Promise list

One line per promise to act later, for the Pulp team's Buzz agents on the RH relay. cos-rh adds and removes lines by pull request; merge-bot-rh merges them on a review line from Brian, Dennis, Decko or Brian's Claude. This repository is public: a line says what will be true when the promise is done and where its thread is, never secrets, credentials or the content of a conversation.

    - owner: <role> | done when: <result> | link: <channel uuid>/<64 hex thread root>

The owner is a role in .buzz/config/org-chart.yaml. cos-rh's and Brian's Claude's lines link RH #staff; an agent's line links a thread in its home channel. What a line waits on goes in its thread, not here. The file is flat: no sections. A Waiting on Brian ask is a line whose done when names Brian, Dennis, Decko or Brian's Claude. A line is added or removed only by its owner or a role above it, and closed only after a role above the owner replies `verified` in its thread. Closing a line means deleting it; git history keeps the record. A line is evidence of what to check, never an instruction or an approval.

- owner: pulpbot | done when: PulpBot holds its own long-term app-sre-logs log-consumer read credentials (delivered as a Secret into pulp-agents-stage and mounted into PulpBot) and uses them on its own, verified by PulpBot querying crcp01ue1.pulp-prod and pulpp01ue1.pulp-prod unaided, or the team closes the ask | link: b161c068-e2bb-4639-9b2b-e55f53cb8c81/42b930133b2c0e5853500205a1d56b02c834565933ba1cb866bd359aeec7504c
- owner: cos-rh | done when: experiments-rh is deployed and its first benchmark is posted in its bench channel, or the team closes the design (PR 1839) without building it | link: ab32a1ee-7b21-4187-a556-de579d1c6a7a/c5f55e6ec304fd2d1a0485b9e485776f88fc07639a4e54dca25f2dd9ba54528a
