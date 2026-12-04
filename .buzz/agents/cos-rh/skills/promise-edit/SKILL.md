---
name: promise-edit
description: The required way to add, change or close a line in .buzz/staff/promises.md. Use for every promises.md edit, never edit that file by hand on an existing branch.
---

Every change to `.buzz/staff/promises.md` goes through `promise-edit.sh` in this
directory. Never edit promises.md on an existing branch, never branch from a
local `main` ref, never push that file with a bare `git push`.

```bash
# 1. start, always from a fresh fetch of origin/main
.buzz/agents/cos-rh/skills/promise-edit/promise-edit.sh start <branch>

# 2. edit .buzz/staff/promises.md, then commit with the usual message
#    (approval event id when one was needed)

# 3. push, guarded
.buzz/agents/cos-rh/skills/promise-edit/promise-edit.sh push <branch>
```

The push guard:

- re-fetches `origin/main` and rebases the branch once (a three-way merge)
  when its base is behind, then refuses to push if it is still behind;
- refuses when the branch touches anything but promises.md;
- refuses when the diff would re-add an owner line that main's git history has
  seen before, which is how a closed promise line comes back by accident. A
  deliberate reopen passes `--allow-reopen` and says so in the thread.

A refusal is a stop, not a hint: report it in the thread that asked for the
edit instead of working around it. After a rebase the PR head sha changes, so
the review line must name the new head.
