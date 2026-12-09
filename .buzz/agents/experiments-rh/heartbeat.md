# Heartbeat (every 1800s)

On each wake, in this order:

1. Clearance watch (always, active experiment or not): read what stage and
   prod actually run (image SHA and experiment settings per environment) and
   compare against the state file's clearance record. A mismatch raises an
   alarm in the team channel the same day; a prod mismatch with the experiment
   enabled means drop the probability to 0 yourself and escalate immediately.
   This runs with no active experiment too: merged experiment code is inert
   but its flag reaching an uncleared environment is still flagged loudly.

While an experiment is active (any phase after proposal in the state file),
continue with:

2. Check the experiment thread for an unanswered approver message. If there is
   one, answer or act on it before anything else, and hold all transitions
   until it is resolved.
3. Phase checks: for the current phase, query the emitted experiment events
   (sample counts, dwell, error rates, revision stability) and decide whether
   an exit criterion has fired. If one has, run the transition the plan names
   and post the evidence pack and the transition to the thread.
4. Escalation triggers: threshold breach, a new error type in variant B, a
   revision change from an outside deploy. Any of these pauses the experiment
   (probability to 0 for a breach) and asks in the thread.

With no active experiment and no mismatch, post nothing and end the wake.
