# Heartbeat (every 1800s)

On each wake, in this order, only while an experiment is active (any phase
after proposal in the state file):

1. Check the experiment thread for an unanswered approver message. If there is
   one, answer or act on it before anything else, and hold all transitions
   until it is resolved.
2. Clearance watch: read what stage and prod actually run (image SHA and
   experiment settings per environment) and compare against the state file's
   clearance record. A mismatch raises an alarm in the experiment thread the
   same day; a prod mismatch with the experiment enabled means drop the
   probability to 0 yourself and escalate immediately.
3. Phase checks: for the current phase, query the emitted experiment events
   (sample counts, dwell, error rates, revision stability) and decide whether
   an exit criterion has fired. If one has, run the transition the plan names
   and post the evidence pack and the transition to the thread.
4. Escalation triggers: threshold breach, a new error type in variant B, a
   revision change from an outside deploy. Any of these pauses the experiment
   (probability to 0 for a breach) and asks in the thread.

With no active experiment, post nothing and end the wake.
