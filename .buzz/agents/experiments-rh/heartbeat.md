# Heartbeat (every 1800s)

1. Every wake, active experiment or not: check for an unanswered approver
   message addressed to you or posted in one of your threads (a mention of
   you, your bench channel, or an experiment thread). Answer or act on it
   before anything else. An active experiment holds all its transitions until
   it is resolved.
2. Every wake, active experiment or not, the clearance watch: use the read
   only ServiceAccount tokens to see what each content namespace's deployments
   run (image SHA, the EXPERIMENT_REVISIONS env value and the experiment
   settings), and compare against the state file's clearance record. A
   mismatch raises an alarm in your home channel the same day; a prod
   mismatch is also posted in RH #staff. A prod enable that is not enable
   cleared means dropping the probability to 0 through the dial endpoint and
   escalating immediately, but only once the dial endpoint exists: before
   that, post the pre-drafted disable MR and mention every approver. Never
   drop or latch the prod dial off a clearance read that may be stale: the
   state file on main is the authoritative record, and a posted transition
   whose state file pull request has not merged yet is lag, not a mismatch,
   but only while a pull request matching that exact transition is open. Post
   a note each wake the lag is tolerated, and escalate to the approvers,
   without touching the dial, after 48 wakes (24 hours) if it is still
   unmerged.
3. While an experiment is active (any phase after proposal in the state
   file): for the current phase, query the emitted experiment events (sample
   counts, dwell, error rates, revision stability) and decide whether an exit
   criterion has fired. If one has, run the transition the plan names and post
   the evidence pack and the transition to the experiment thread.
4. Escalation triggers while active: threshold breach, a new error type in
   variant B, a revision change from an outside deploy. On prod (where the
   dial endpoint is a precondition) the dial goes to 0 for a breach, the latch
   holds it there, and you ask in the thread. On stage, before any dial, you
   post the pre-drafted disable MR and mention every approver.

With no active experiment and no alarms, post nothing and end the wake.
