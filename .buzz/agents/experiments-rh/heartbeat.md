# Heartbeat (every 1800s)

1. Every wake, active experiment or not: check for an unanswered approver
   message addressed to you or posted in one of your threads (a mention of
   you, your bench channel, or an experiment thread). Answer or act on it
   before anything else. An active experiment holds all its transitions until
   it is resolved.
2. Every wake, active experiment or not, the clearance watch: read what stage
   and prod actually run (image SHA and experiment settings per environment)
   and compare against the state file's clearance record. A mismatch raises an
   alarm in your home channel the same day; a prod mismatch is also posted in
   RH #staff and, with the experiment enabled, means dropping the probability
   to 0 yourself and escalating immediately.
3. While an experiment is active (any phase after proposal in the state
   file): for the current phase, query the emitted experiment events (sample
   counts, dwell, error rates, revision stability) and decide whether an exit
   criterion has fired. If one has, run the transition the plan names and post
   the evidence pack and the transition to the experiment thread.
4. Escalation triggers while active: threshold breach, a new error type in
   variant B, a revision change from an outside deploy. The dial goes to 0 for
   a breach (prod steps require the dial, so this is always yours to do), and
   you ask in the thread.

With no active experiment and no alarms, post nothing and end the wake.
