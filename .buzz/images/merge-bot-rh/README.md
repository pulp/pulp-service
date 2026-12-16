# merge-bot-rh

Merges the Pulp team's Buzz agent pull requests in pulp/hosted-agents by code, so routine agent changes land without
anyone admin merging them. No model decides anything.

**It is automation plus an audit trail, not a fence.** It merges with the hosted-pulp-bot token, which cos-rh and
PulpBot also hold (Brian chose one shared GitHub identity), and that token is an admin on the repository. Anything
holding it could merge without the bot, and people with write access can still merge by hand: the repository has no
code owner rule for these paths. What makes it auditable is the trailer: every merge it makes ends with
`Merged-by: merge-bot-rh` and `Review-events: <event ids>`, so the auditor can flag any merge on a Buzz path that lacks
them.

- **Its business:** pull requests from a branch of pulp/hosted-agents itself whose every changed file is on a Buzz path
  (`.buzz/`, `deploy/buzz-agents*`, `.github/workflows/build-buzz-*`). Forks, drafts and anything else are left alone.
- **Rules:** `.buzz/config/merge-bot/change-types.yaml` maps paths to change types, who may author each and the review
  each needs; `.buzz/config/merge-bot/roster.yaml` names the review channel (RH #staff), the org chart and the login
  roles. All are read from `main` only.
- **Login roles:** bmbouter is Brian's Claude, which pushes as bmbouter; a line from Brian, Dennis or Decko approves
  its pull requests and its own line never does. hosted-pulp-bot is shared by cos-rh and PulpBot, so its pull requests
  take PulpBot's role: none merges alone, and each needs a line from Brian's Claude or a person.
- **Enforcement** (the bot, its config, the org chart, its build and deploy, and auditor-rh) may be authored only from
  the bmbouter login and approved only by Brian, Dennis or Decko.
- **A review line** is a Buzz post in RH #staff: `review: pulp/hosted-agents#<n> <40 hex head sha> approve`. The bot
  verifies its signature itself, and counts it only from a role the type names, other than the author's and not below
  it on the org chart.
- **Merging** is a squash pinned to the reviewed head sha. When it does not merge, it says why in one comment per head
  and decision. Rate limits are waited out per call.
- **Its clone heals itself:** it reads modes and renames from a blobless clone in `/state`. When git fails there, it logs
  the command and git's stderr (the token masked), wipes the clone, makes it again and retries once; a second failure
  waits for the next pass. The token reaches git as a header through the environment, never in a URL, so it is not
  written into the clone's config and git does not fall back to anonymous fetches.
  A timeout (`GIT_TIMEOUT_S`, 300 s) is the network, not the clone: it is logged and left for the next pass, with no
  wipe. git's own gc runs inside the fetch, never detached beside the next one.
- **It says it is alive:** after a pass it logs `pass: <open> open, mine, waiting, merged, refused, unread, errors`
  when the counts differ from the last pass, and otherwise every `HEARTBEAT_S` (1800 s). A quiet log with no such
  line for longer than that means the loop is stuck.
- **Deploy:** the Deployment pins the image by registry digest before it runs (a test checks this).

Copied from bmbouter/cluster `images/merge-bot` (signature check, review line format, forbidden file shapes), with a
GitHub layer and without its inspector, rotations, pins and renders.

`python3 -m unittest discover -s .buzz/images/merge-bot-rh/tests`
