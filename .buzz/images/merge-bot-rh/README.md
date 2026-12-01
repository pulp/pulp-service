# merge-bot-rh

Merges the Pulp team's Buzz agent pull requests in pulp/pulp-service by code, so routine agent changes land without
anyone admin merging them. No model decides anything.

- **Its business:** pull requests whose every changed file is on a Buzz path (`.buzz/`, `deploy/buzz-agents*`,
  `.github/workflows/build-buzz-*`). Any other pull request is left alone.
- **Rules:** `.buzz/config/merge-bot/change-types.yaml` maps paths to change types and the review each needs;
  `.buzz/config/merge-bot/roster.yaml` names the review channel (RH #staff) and the org chart, whose roles, Buzz keys
  and GitHub logins say who may approve. Both are read from `main` only. The roster's `login_roles` maps bmbouter to
  Brian's Claude, which pushes as bmbouter: its pull requests need a line from Brian, Dennis or Decko, and its own
  line never approves them. hosted-pulp-bot is cos-rh.
- **A review line** is a Buzz post in RH #staff: `review: pulp/pulp-service#<n> <40 hex head sha> approve`. The bot
  verifies its signature itself, and counts it only from a role the type names, other than the author's and not below
  it on the org chart.
- **Merging** is a squash pinned to the reviewed head sha, with the change types and reviews in the commit message.
  When it does not merge, it says why in one comment per head and decision.
- **Not enforced here:** the repository has no code owner rule for these paths, so people with write access can still
  merge them by hand. That is a team repository setting, not part of this bot.

Copied from bmbouter/cluster `images/merge-bot` (signature check, review line format, forbidden file shapes), with a
GitHub layer and without its inspector, rotations, pins and renders.

`python3 -m unittest discover -s .buzz/images/merge-bot-rh/tests`
