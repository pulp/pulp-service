# experiments-rh: the experiments agent (design for review)

Status: draft for team review. Nothing in this file is deployed or decided until
the team approves the pull request carrying it. Working name experiments-rh.

## What it is

One AI agent that owns A/B performance experiments for hosted Pulp end to end:
proposing them, running them on stage, walking them through a progressive prod
rollout, evaluating the outcomes, handling revisions, and carrying the final
go with A or B. It runs as its own always-on pod beside PulpBot
(pulp-agents-stage, EnMaaS gateway), with long running, resumable focus on the
experiment lifecycle. PulpBot stays the general purpose operations agent;
experiments-rh does one job.

## Background: the machinery that already exists

Verified on main, 2026-12-09:

- `pulp_service/app/experiments.py`: per request random assignment (variant B
  with probability p, else A). Only one variant runs per request. Emits a JSON
  log line on the `pulp.experiment` logger per eligible call: event
  (`ab_experiment` or `ab_experiment_skipped` with reason), exp_id, variant,
  p_candidate, correlation_id (django-guid), outcome, error_type, duration_ms,
  result_count, and context (serving_mode, is_root, candidate_count,
  directory_count, deployment_revision).
- SQL level annotation: an execute_wrapper injects `/* pexp=<exp> v=<variant> */`
  into the SQL of the measured section, so RDS Performance Insights and slow
  logs can attribute DB work per variant.
- Configuration is three env vars on the content deployment
  (`PULP_CONTENT_DIRECTORY_AB_ENABLED`, `_PROBABILITY`, `_REVISION`), defaulted
  off, set per environment as app-interface parameters, applied by restarting
  content workers.
- The first real experiment, PULP-2505 (directory membership dates), with a
  test plan in `docs/test_plans/0004-Directory_Membership_Dates.md` and an A/B
  experiment guide in the internal pulp-docs.
- Task profiling from DB stored profiling configs (patches 0087, 0088).
- Read paths for evaluation: CloudWatch Logs (the shared Pulp agents
  credential, read only: the Pulp app and gateway log groups, including
  experiment dispatch and outcome records), Sumo Logic (the Akamai edge
  index rh_akamai), RDS Performance Insights (per person AWS credentials; the shared
  credential covers CloudWatch logs only), OpenShift read (per
  person tokens). No GABI (Brian, 2026-12-16): if an experiment needs a
  database fact, the experiment code logs it in its own outcome records and
  the fact is measured from CloudWatch.

## Autonomy model

The goal (Brian, 2026-12-09): high human observability, a human can be brought
in when needed, but the agent carries the whole lifecycle on its own.

- One yes at the start, to the pre-registered plan, bound to a version: the
  yes cites the test plan's commit SHA, and the test plan is frozen from that
  moment. Any edit after the yes voids it: the agent stops and asks again.
  The plan names the metric, the thresholds, the rollout schedule (for example
  5, 20, 50 percent), the dwell per step, and the rollback triggers. That yes
  is the go for every step the plan names.
- Inside the plan the agent runs alone: enable on stage, check exit criteria,
  evaluate, raise the percentage, handle revisions, and execute the go with A
  or B when the mechanical rule fires.
- Every transition and every evidence pack is posted to the experiment thread,
  so any approver can watch or interject at any point. The agent pauses if an
  approver asks something.
- Ask again only when reality leaves the plan: a new failure type in B, a
  threshold breach, contamination by an outside change, or anything the plan
  did not name.
- Risk reducing actions never wait for anyone: lower the percentage, pause,
  disable. The agent may only make an experiment smaller on its own authority,
  never bigger.

## Experiment lifecycle

The state artifact is a YAML file per experiment, `docs/experiments/<EXP>.yaml`
in this repo (public: structured state and links only, never secrets,
conversation content, customer domain names, or tenant or org ids; a canary
domain is referred to by a label, and the label to domain mapping stays in the
thread). One Jira epic per experiment mirrors it for tracking: creating the
epic and commenting or transitioning it needs no extra yes, since the plan the
team approved already named the epic. Initially one experiment at a time; the
schema supports N.

Phases, each with entry and exit criteria:

1. Proposal. A teammate describes a candidate. The agent writes the test plan
   (`docs/test_plans/NNNN-*.md`, following 0004) with a pre-registered decision
   rule: primary metric, thresholds, required samples per variant, rollout
   schedule, dwell times, rollback triggers. Exit: a yes in the thread to the
   plan; the candidate code exists on its own image tag, never in the shared
   patch series; the env vars are added (enabled off); a dedicated stage
   experiment deployment (build item 5) runs that image, its own ClowdApp
   target and route, so nobody's promotion of the shared stage deployment can
   overwrite the candidate or be blocked by it.
2. Stage soak. Enabled at the plan's stage probability. Exit criteria checked
   from log data: sample counts met, dwell met covering a traffic mix, error
   rate delta within threshold, no new error types in B.
3. Stage evaluation. The agent posts the evidence pack and a mechanical
   verdict against the pre-registered rule. Exit: the plan's stage gate fires
   (the rule passes) or the agent escalates. When the gate fires, the cleared
   revision merges into the shared patch series by a normal PR with a review
   line: a mechanical go for content the plan already approved, not a new
   decision. The rule, once pre-registered, cannot be edited after
   data collection starts; if it must change, that is a new proposal and the
   window restarts.
4. Prod progressive rollout. Precondition: the dial endpoint exists (build
   item 1) and the agent holds its token; no prod step runs while a change
   still costs an app-interface merge plus a worker restart, because a step
   that cannot be reversed in minutes is not safe to walk up on its own.
   Before that the pipeline stops at stage evaluation. With it: the plan's
   schedule, for example 5, 20, 50 then a ship decision. Each step: verify
   exit criteria of the previous step, raise the dial to the step's value
   (the endpoint refuses a raise above the environment's cap, set by
   app-interface where the agent cannot write), verify the new probability
   from the per event p_candidate field, reset the sample window, dwell.
5. Decision. Go with B means a code PR making B the default and retiring the
   experiment. Stay with A means disabling it. In both cases the evidence pack
   and verdict are posted first and the outcome recorded in the internal
   site repo. The public state file carries the verdict only; outcome prose
   is one of the never items in the privacy rule below.
6. Revision. See below. A revision re-enters at stage soak, not at the current
   prod percentage.
7. Rollback, available at any time. With the dial (a precondition for any prod
   step): the agent drops the probability to 0 itself through the endpoint,
   within minutes, then posts what happened. Before any prod step exists,
   rollback of a stage experiment is disabling the env var by MR: the agent
   posts the pre-drafted MR and mentions every approver.

## The evidence pack

The same fixed format every time, posted to the thread and the epic:

- Sample accounting per variant, phase, revision and window, including
  ab_experiment_skipped counts by reason. Skipped counts are reported, never
  dropped.
- Latency distributions per variant: p50, p95, p99 and histograms of
  duration_ms, sliced by is_root and directory_count buckets.
- Error rates per variant by error_type. Any error_type present in B but not A
  is an automatic escalation regardless of rate.
- DB side: Performance Insights comparison of the pexp annotated SQL per
  variant, total DB time and wait profile, to confirm an app level win is not
  just moved cost. DB evidence needs a person's short lived AWS login (the
  agent's standing AWS access is the shared CloudWatch logs Secret only), so a pack missing it says so and waits;
  app level verdicts from the experiment events never wait on a person.
- Profiling output when the experiment touches a task or the redirect path.
- The mechanical verdict: pass or fail against the pre-registered thresholds,
  plus a short plain language recommendation with caveats.

## The experiment status site

A gitlab.cee rendered site (GitLab Pages) shows the status of all
experiments, human understandable and precise: each experiment's phase,
probability in force per environment, revision history, exit criteria
status, evidence links, decision log, and for finished ones the outcome.
Both layers of history live there:

- Active experiments, rendered live from the state files.
- The full history of known experiments, including ones that ran before this
  agent system existed (seeded by the agent in its first assignment, from
  whatever evidence still exists, with each entry saying plainly how much is
  known).

Mechanics (Brian, 2026-12-10: the agent pushes and controls the site repo
itself; 2026-12-11, superseding the token plan below): the agent owns a
single gitlab.cee repository that renders and publishes the site, creating
it with its standing group bot GitLab credential, the same hosted-pulp
group bot token PulpBot holds. It belongs to the agent from launch and
requires no separate project access token; the earlier condition "never
the alcove-bot group bot token" no longer applies. The agent authors
app-interface MRs through the hosted-pulp/app-interface fork (the same path
PulpBot uses; it holds no write access to service/app-interface itself).
The state files on
main remain the single source of truth: the site content and the renderer
are generated from them, and the agent pushes the rendered result on every
merged state file change, so the site is never maintained by hand and never
drifts from the record. When the site is stale or its pipeline fails, the
agent fixes it and posts what it did in its channel.

Privacy: the public repo is the real boundary, so the state files stay thin.
They carry phase, dates, probabilities, revision strings, the pass or fail
verdict, and links. Metric values from Sumo, rh_akamai, RDS, Jira
text, and decision rationale in prose never land in them: that richer
content lives in the internal site repo or behind the internal links, and
the approver merging each seeding pull request checks the diff against this
list. The site shows exactly what the state files show, under the same list
of never rules (secrets, conversation content, customer domain names, tenant
or org ids; canaries stay labels there too).

The site is internal and stays internal: the gitlab.cee project is private
or internal visibility, Pages access control is on, limited to project
members or Red Hat users, and the site is never published or mirrored to a
public host.

## Canary domains

A separate experiment deployment serving one domain at 100 percent candidate
is for soak and safety: does B survive full real traffic without errors. It is
not for latency comparison, because domains are not exchangeable the way per
request randomization is, and Akamai caching differs per domain. A canary
comparison uses the canary domain against its own pre period baseline (ideally
with a matched control domain, diff in diff), and always reports cache hit
ratios from rh_akamai alongside latency. Sequence: stage evaluation, then
canary soak, then prod percentages.

## Revisions

Every sample is keyed by (exp_id, variant, deployment_revision); the fields are
already in the log line and the SQL comment.

- When candidate code changes, the revision string changes in the same change.
  The agent aggregates within one revision window only.
- A revision restarts the sample window and the phase dwell clock for both
  variants, and the loop re-enters at stage soak.
- If revisions churn more than twice in a phase, the agent recommends reverting
  to stage: a prod experiment under active revision is not measuring anything
  stable.

## Safety when others promote around it

Other agents and humans promote their own work to stage and prod constantly.
The agent never assumes its view of the world holds; it verifies from emitted
data:

- Ground truth per event: variant, probability, revision, correlation id. The
  agent trusts those fields over intended configuration, so an outside deploy
  or env change is detected from the data.
- A new deployment revision from someone else's promotion restarts the sample
  window. If the outside change touches the measured code path, the window is
  contaminated: the agent posts that in the thread and re-baselines or
  escalates.
- If someone restarts workers or changes parameters mid step, the per event
  probability field tells the agent what is actually in force, and the next
  step rebases on that truth.

## Safety with the cumulative patch series

The main hazard (Brian, 2026-12-09): the patch series is cumulative, so every
image built after an experiment patch merges carries it, and anyone promoting
an image carries the experiment work with them.

Failure mode 1, my work gets promoted without me realizing:

- Experiment code stays out of the shared patch series until the stage gate
  fires; merging at the gate is a plan named step. Until then it runs on the
  dedicated stage experiment deployment only, whose image no shared promotion
  references, so no routine stage to prod promotion can carry it, overwrite
  it, or be blocked by it.
- The activation switch is the env var alone, defaulted off and set per
  environment. An image bump by itself can never turn an experiment on.
- Hard pairing in code: the experiment refuses to run unless the configured
  revision equals the build stamped hash of that experiment's patch set, not
  the image git SHA (which changes with every unrelated promotion once the
  patch is in the shared series, and would skip the experiment until an MR
  and a restart). The build stamps the hash; the framework compares and skips
  to A on mismatch. (Today's revision field becomes this; a small code
  change.)
- The watch reads unattended: a standing read only OpenShift ServiceAccount
  token, scoped per content namespace to listing deployments and their images
  and env (created by a human, mounted as a Secret, a yes to add), plus the
  experiment events from Sumo as the behavioral confirmation. The build
  stamps each experiment patch set hash into the image, and app-interface
  exposes it on the Deployment as an EXPERIMENT_REVISIONS env value, so the
  token reads it from the spec and never inspects the registry.
- The agent watches every heartbeat what stage and prod actually run:
  image SHA, the EXPERIMENT_REVISIONS on the deployment and the experiment
  settings, compared against the clearance record in the state file. Any
  mismatch raises an alarm in its home channel the same day, and a prod
  mismatch also goes to RH #staff.

Failure mode 2, something reaches prod before stage testing finished:

- The clearance record has two levels, so routine promotions by others do not
  alarm on inert code: a revision is carry cleared when the stage gate has
  fired and it sits in the shared patch series with the flag off, and enable
  cleared when the plan's schedule allows it to run in that environment. Any
  image may carry a carry cleared revision silently; only the enable state is
  gated and watched.
- A prod deployment enabling something not enable cleared trips the watch.
  Flag off on an uncleared carry is a quiet note in the state file; flag on
  means the agent drops the probability to 0 itself and escalates immediately.
- The clearance record's authoritative copy is the state file on main. A
  transition that has been posted but whose state file pull request has not
  merged yet is lag, not a mismatch, with a bound: it counts as lag only
  while a pull request matching that exact transition is open. The watch
  posts a note each wake that the lag is tolerated, and escalates to the
  approvers after 48 wakes (24 hours at the 1800 second heartbeat), without
  ever touching the dial, if it is still unmerged. It never drops or
  latches the prod dial off a possibly stale read.
- Discipline of threes: one experiment revision is exactly one patch set, one
  image tag, one state file entry. The patch, the flag and the revision string
  travel together or not at all, so no half-live experiment state exists.

## What must be built

1. Dial endpoint (medium, code change). A narrow authenticated endpoint on the
   Pulp API, one token per environment held as a standing Secret by the agent,
   accepting (experiment, probability) and enforcing the safety asymmetry in
   code: any value below the current one is accepted, a raise above the
   environment's cap is refused. The cap is an app-interface parameter, where
   the agent cannot write; the step schedule in the plan says when the cap is
   raised, one step at a time, by the fork-path MR AppSRE merges. The framework
   reads the dial through a short cached lookup (1 to 5 second TTL); the dial
   overrides the env var probability when set, the env var keeps the enable
   and the cap, and stage and prod have separate dials and tokens. After an
   emergency drop to 0 the dial latches at 0 and accepts no raise until a
   person resets it. The cap defaults to 0, and the dial is ignored while the
   enable env var is off. Every accepted change is logged and posted. The
   dial fails closed: the effective probability is 0 while enable is off,
   otherwise the smaller of (the dial when set, else the env value) and the
   cap, and 0 on any dial lookup error, a missing or unparseable cap, or a
   latched dial. A lookup failure can never fall back to the env value and
   quietly undo an emergency drop.
2. Patch set hashing and stamping (small, code change). The build stamps two
   things into the image: the hash of each experiment's patch set (the pairing
   the framework checks, skipping to A on mismatch) and the
   EXPERIMENT_REVISIONS list the clearance watch reads.
3. Experiment state file and CI validation (small, this repo). The schema
   above plus a CI check that phase transitions in history have decision log
   entries.
4. Profiling config management (small, code change). Profiling configs are DB
   rows today; a management command or Django admin registration gives the
   agent a draft only representation and a human execution path.
5. Dedicated stage experiment deployment (medium, app-interface MR): its own
   ClowdApp target, image and route, so the candidate never touches the shared
   stage deployment. The canary variant of the same machinery (a domain routed
   to an experiment deployment) comes later and reuses it.
6. Clearance watch credentials (small, platform work by a human): the read
   only OpenShift ServiceAccount token scoped to deployment reads in the
   content namespaces, and the Sumo, dial and GitHub secrets plus the Jira
   and GitLab credentials in the agent's
   own Secret. The shared pulp-agents-cloudwatch-logs Secret arrives by the
   app-interface MR (log-consumer-pulp-agents, the same Secret PulpBot
   mounts) and is mounted by the deploy entry, not the agent definition.
   Each is a yes in the thread before it is created; the CloudWatch share
   and the Jira, GitLab and Sumo credentials have their yes (Brian,
   2026-12-11: experiments-rh gets them from launch).
7. An experiment summary skill wrapping the per variant Sumo aggregate
   (agent buildable on day one with existing access).
8. The status site repo (GitLab side, one time, human set up): a gitlab.cee
   repository owned by the team, pages publishing enabled, and a project
   token scoped to it for the agent. The agent builds the renderer and pushes
   the rendered site from the state files, and seeds the historical entry
   data.

## Who merges what

The agent's own experiment paths are the agent's own to merge; every Buzz
path still needs a person. Named, so no transition is ambiguous:

- The agent's own experiment pull requests: state files
  (`docs/experiments/**`), its experiment code, the patch series merges the
  plan names after the stage gate has fired, and its follow up pull
  requests. The agent merges them itself, with no third party reviewer
  (Brian's decision, 2026-12-14, Brian's Claude, staff 2e40cabf: the agent
  owns its experiments end to end; widened 2026-12-16, staff 0ab7e7e6, from
  the state file only rule). The agent opens and merges each pull request
  as the team bot hosted-pulp-bot, the login every RH agent shares; that
  login is admin on the repository and branch protection requires no
  approving review, so this is a charter rule, not a technical one. Before
  each state file merge it checks the diff against the thin content list in
  the status site section itself (phase, dates, probabilities, revision
  strings, verdict, links; nothing else), including seeding pull requests,
  and every merge waits for every required check to pass; a failed check or
  a finding that questions the record's facts is fixed first, never merged
  over. These paths sit outside the Buzz paths, so merge-bot-rh is not
  involved and no change type is needed or wanted.
- Buzz paths (`.buzz/**`, `deploy/buzz-agents/**`): unchanged, the existing
  definition change process owns them.
- app-interface MRs (promotions, enable flags, caps, env vars, cleanups):
  authored, opened and landed by the agent itself through the
  hosted-pulp/app-interface fork (the group bot cannot branch in
  service/app-interface, so the branch is pushed to the fork and the MR
  opened against service/app-interface), with no yes per push (widened
  2026-12-16, staff 0ab7e7e6). The agent /lgtms the MR once its checks pass
  and merges it when the self service approver rules let it; when the list
  does not yet cover alcove-bot or a Pulp identity, a person lands it until
  that lands. The agent never writes service/app-interface directly. Stage
  rollback enables and every cap raise go through this path, which is one
  reason each is pre-drafted.
- The agent's own definition files: the existing definition change type,
  review lines from the approvers, same as any agent.

Every prod enable or cap raise MR, whichever path it takes, must cite three
things in its description: the yes event id in the thread, the plan's commit
SHA that yes froze, and the link to the stage gate evidence. Whoever lands it
checks all three against the thread before merging. Independent of the
agent's own word, this is the check that keeps unreviewed prod exposure out.

## Asks that need a yes before launch

1. Resolved 2026-12-11, no longer an ask: no new GitHub account (Brian, via
   Brian's Claude). Every RH agent, experiments-rh included, uses the team
   bot hosted-pulp-bot; its token is the standing secret of item 2, and the
   org chart entry is `experiments-rh: {reports_to: cos-rh}` with no github
   login of its own. The roster's existing hosted-pulp-bot line already
   gives that login the lowest role, so nothing from it merges alone
   (superseded for state files 2026-12-14: see Who merges what; the agent
   merges its own docs/experiments pull requests itself).
2. The standing secrets of build item 6, each created only after approval.
   Note what the watch token can see: Deployment specs can carry inline env
   values, so a deployment reader in a namespace sees that namespace's
   configuration. The token is scoped per namespace, one per content
   namespace, exactly to bound that. The pod runs in the stage namespace, so
   it holds the prod dial token and the prod reader token too: each is scoped
   to a single purpose (one dial, one namespace's deployments) and that
   exposure is accepted deliberately, written here so the yes is informed.
   The Sumo role is search only, and the GitHub token is the shared
   hosted-pulp-bot token PulpBot already holds (sha256 match, Brian's
   Claude, 2026-12-11). This
   Secret also holds the Atlassian API token and Jira username and the
   gitlab.cee group bot token (GITLAB_TOKEN, the same credential PulpBot
   holds; superseded 2026-12-11: no separate site repo token). The shared
   pulp-agents-cloudwatch-logs Secret is mounted separately, not in this
   agent's own Secret.
3. The status site repo: created by the agent itself, at launch, with its
   standing group bot GitLab credential: a private or internal gitlab.cee
   repository with pages publishing enabled. The agent owns it, renders the
   site from the state files and pushes the rendered result. Read the
   charter's status site section for the full rails.

## Charter rails (summary)

Read only by default. Drafting test plans, MRs, PRs, state file entries and
evidence packs is always allowed. Within the plan's named steps the agent acts
alone. Outside the plan, or on any escalation trigger, it asks in the thread.
It never writes to a database (it holds no database access at all; the dial endpoint is
its one write shaped action, possible only below the current value or up to
the cap), never restarts or scales workers, never holds a long lived AWS
credential (per person DM tokens only, the same flow PulpBot uses; its
one standing cluster credential is a read only ServiceAccount token that can
list deployments and nothing else), never puts secrets, conversation content,
customer domain names or tenant or org ids in this public repo, never merges
into the shared patch series before the stage gate, never holds merge rights
on any repository except its own experiment pull requests (state files,
experiment code, post gate patch series merges, follow ups: Who merges
what), never edits a pre-registered rule
after data collection
starts, never suppresses a variant's data, and never decides a go/no-go
outside the pre-registered rule without a human.

## Rollout plan for the agent itself

After the team approves this PR:

1. The team says yes, in the launch thread, to each ask above that needs one
   (the new GitHub identity first, since every PR the agent opens depends on
   it).
2. Brian's Claude mints the identity: a new key pair, the Secret
   `agent-experiments-rh` (nsec, auth tag, transcript and usage tokens), and
   the home channel (an #experiments-bench on the relay).
3. Brian's Claude builds the image tag `buzz-agent-experiments-rh-v0.1.0`.
4. An app-interface MR adds the SaaS target for this deployment and the
   standing secrets of build item 6 (cluster access and Vault are human
   territory), opened and landed by an approver from the agent's posted
   diffs.
5. cos-rh lands the deployment manifests (model on the auditor and PulpBot
   ones: deployment, service, PVC, network policy) with the real pubkey and
   image digest, together with a working backup of the state volume on Red
   Hat infrastructure (the platform's volume backup, not anything the agent
   or another Buzz process hosts). Long running resumable focus lives on
   that PVC, so a proven restore is a launch condition, not a follow-up: the
   first benchmark runs only after a backup has been restored once on
   purpose.
6. Post-launch liveness switch-on: once the pod first runs (its transcripts sidecar's tick port
   answers), cos-rh opens a PR adding `in_service: true` to .buzz/agents/experiments-rh/agent.yaml.
   promise-watcher-rh generates liveness-<role> outputs only for agents carrying that marker (PR #1871,
   2026-12-13), so until this step lands the agent's heartbeat is not watched; after it lands, a pod
   that disappears pages stale as for any other agent.
7. First benchmark in #experiments-bench, then its first real assignment:
   seeding the historical experiment data into the state files and bringing
   the status site live, then the PULP-2505 evaluation on stage whenever the
   team wants it.

Until step 5 merges, nothing runs.
