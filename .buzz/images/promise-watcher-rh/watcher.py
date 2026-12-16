#!/usr/bin/env python3
"""promise-watcher-rh: the RH org's copy of Personal's promise-watcher (bmbouter/cluster images/promise-watcher,
copied 2026-12-01 for RH parity phase C; code is copied, never shared at runtime). Differences from Personal:

- Forge: GitHub. Promises, the org chart and agent definitions are read from pulp/hosted-agents main
  (.buzz/staff/promises.md, .buzz/config/org-chart.yaml, .buzz/agents/<slug>/agent.yaml). `pr` and `github` refs
  both read GitHub; checks and `file` refs name pulp/hosted-agents; `ci <repo> <sha>` reads GitHub commit statuses
  and check runs. It polls; there are no webhooks.
- No board: `decision` refs are refused (RH has no board). No promise posts;
  cos-rh opens promise PRs itself. No exec-audit job.
- Wakes are served over HTTP (GET /wakes/<role>.json on PORT) inside the namespace, not written to ConfigMaps.
  The agents' heartbeat gate fetches its own file.
- Roles: the CoS is cos-rh; the people are Brian, Dennis (dkliban) and Decko (ddebrito), equals, and a role may
  report to several of them. People get no wakes; asks to Dennis or Decko are reminded at 24 h and never escalated;
  nothing here ever posts to or mentions Brian (as on Personal).

What follows is Personal's description, which holds with those differences.

promise-watcher: unblocks promises by code (Brian's promise model, 2026-11-12).

A promise in bmbouter/agents staff/promises.md is open until it is done or blocked. A line may end with a check
(bc-verify, Brian 2026-11-16): `| check: pr <repo>#<n> merged`, `| check: file <repo> <path> contains <text>` or
`| check: file <repo> <path> lacks <text>`, the repo bmbouter/agents or bmbouter/cluster. When the check holds, the
watcher posts a bare `verified` in the promise's thread mentioning the owner, then a `checked: <check> holds` note
that mentions the owner too.
merge-bot counts that `verified` only for a line with a check, and only after it tests the check again itself.
 Blocked is a post in the
promise's thread whose first line is exactly `blocked: <ref>`, from the owner or a role above it in
config/org-chart.yaml (signature checked here). A ref is one of:

  promise <8 or 64 hex thread root>   another open promise; resolved when its line leaves staff/promises.md
  decision <id>                       a decision id or a project/goal id in bmbouter/board projects.yaml;
                                      resolved when it leaves the file (or the goal's stage becomes done)
  pr <org>/<repo>#<n>                 a PR (on RH, a GitHub PR); resolved when it is merged or closed
  github <org>/<repo>#<n>             a GitHub PR, when GITHUB_REFS is on
  until <YYYY-MM-DDTHH:MMZ> <reason>  a time (Brian's Claude, #staff 6f84bc4d e69d918b, 2026-11-24); resolved when it
                                      passes. The reason is required; the time must be after the marker and at most
                                      UNTIL_MAX_S after it. The ref is `until <time>`, without the reason. Its
                                      `unblocked:` does not count as the promise moving (the tick and the board), so
                                      an owner quiet for the stall time by then is escalated at once.

Nothing else: a free text blocker is refused. An ask for Brian is a decision ref, never a promise of Brian's.
A block that was wrong, or is no longer what the promise waits on, is withdrawn (Brian's Claude, #staff 4dbdac54,
2026-11-25) by the owner or a role above it with a post whose first line is `withdrawn: <ref> [why]`, the ref as
the block wrote it (an until block's without its reason). It drops that block with no `unblocked:` reply; one from
another key, or naming no open block of the thread, gets an `ignored:` reply and changes nothing.
When a ref resolves, the watcher replies in the waiting thread with a first line
`unblocked: <ref> <how it resolved>`, mentioning the owner (the mention wakes an agent). A marker it refuses
gets a reply whose first line is `ignored: <marker id8> <why>`, so the board and the CoS tick, which read the same
markers without checking signatures, leave it out too.

It keeps no state of its own: every pass derives each thread's blockers from the thread. On RH there is
no /hook (a POST gets 405). It polls the relay for new `blocked:` posts and runs a full pass every RECONCILE_S.

Personal's second job (exec-audit of OpenShell sandboxes) is left out: RH runs none.

Third job (RH parity, 2026-12-01): after each full pass it keeps every owner's own promise states in memory and
serves them at GET /wakes/<role>.json on the namespace Service promise-watcher-rh:8080 (no ConfigMaps, no Kubernetes
API access). An owner's file lists each of its open promises whose last `unblocked:` from this watcher (with nothing
else still blocking it), or whose `verified` on a check, is newer than the owner's last post in the thread. The
heartbeat gate's promise-check in agent-base fetches its own file and wakes the owner once for each. No allowlist
holds this watcher's key: its mentions wake no one, the gate does.

Personal's fourth job (promise posts opened as PRs from the watcher's own forge login) is left out: on RH an owner's promise line
lands through a pulp/hosted-agents PR that merge-bot-rh merges.

Fifth job (Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops, pieces C1, A2 and A3): waits and asks,
read each full pass from every agent's home channel and CHANNELS over the last STOP_WINDOW_S ("Waits and asks"
below). A wait (`wait: <ref> | then: <next step>`, a top level post of the owner's) gets `woke: <ref> <how>` when its
ref resolves or after 7 days; an ask (`Waiting on <name>: ...`) gets a `reminder:` mentioning its decider at 4 h
(Dennis, Decko: 24 h; Brian: none) and an `escalated:` mentioning the role above at 24 h (never to a
person), and `blocked: ask <id>` resolves when it is
answered. The owners' wakes files carry wait, asked and answered wakes beside the promise ones.

Sixth job (Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops, pieces B1 to B3): freshness. Every
FRESHNESS_S it reads each declared output's age (.buzz/config/freshness.yaml on pulp/hosted-agents, agents'
agent.yaml `outputs:`, and each agent's liveness from its transcripts sidecar's tick port, buzz-transcripts v0.1.4 up); a stale one gets a top level `stale: <id> ...`
post in its owner's home channel and a stale wake, `fresh: <id>` in that thread once it moves, and one `escalated:
stale <id>` up the org chart after STALE_ESCALATE_S of owner silence ("Freshness" below).

  promise-watcher run     serve /hook and loop forever
  promise-watcher once    one full pass, then exit
  promise-watcher check   one full pass that posts nothing; prints what it would post
"""
import datetime
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

GITHUB_API = os.environ.get("GITHUB_API", "https://api.github.com")
GITHUB_RAW = os.environ.get("GITHUB_RAW", "https://raw.githubusercontent.com")
# No GitHub credential (review of pulp-service#1756): pulp/hosted-agents is public, so every read is anonymous. Files
# come from raw.githubusercontent.com, outside the API's limit. API reads (PR state, CI, commit history) count against
# GitHub's anonymous 60 an hour, which is per egress IP and shared with every other tenant behind it; a conditional
# 304 counts too (measured). So this keeps its own budget: at most API_BUDGET API calls in any rolling hour, and a
# ref that needs one past it reads as unknown until the next pass. A token file is used only if one is ever mounted.
API_BUDGET = int(os.environ.get("API_BUDGET", "40"))
TOKEN_FILE = os.environ.get("GITHUB_TOKEN_FILE", "")
NSEC_FILE = os.environ.get("BUZZ_NSEC_FILE", "/run/secrets/agent/nsec")
TAG_FILE = os.environ.get("BUZZ_TAG_FILE", "/run/secrets/agent/auth-tag")
RELAY = os.environ.get("BUZZ_RELAY", "wss://buzz-rh.bouterse.casa")
BUZZ = os.environ.get("BUZZ_BIN", "/usr/local/bin/buzz")
CHANNELS = [c for c in os.environ.get("CHANNELS", "").split(",") if c]
# Every channel an open promise line links, as of the last full pass (board goal platform/agent-promise-threads,
# 2026-11-19): a Personal agent's promises live in its home channel, which merge-bot requires a new line to link, so
# the lines say where to read and poll besides CHANNELS. A channel this watcher holds no seat in fails to read, logged.
_LINE_CHANNELS = set()
AGENTS_REPO = os.environ.get("AGENTS_REPO", "pulp/hosted-agents")
BOARD_REPO = ""  # RH has no board: decision refs are refused
GITHUB_REFS = True  # pr and github refs both read GitHub
PORT = int(os.environ.get("PORT", "8080"))
POLL_S = int(os.environ.get("POLL_S", "20"))
RECONCILE_S = int(os.environ.get("RECONCILE_S", "1800"))
TRIGGER_MIN_S = int(os.environ.get("TRIGGER_MIN_S", "300"))  # a triggered full pass runs at most this often
BC_KEY = "b2c27984dfa4d40e8a221f76015b51202856735a3e65df03e374114419d2b4db"  # Brian's Claude's RH key only
# RH roles (the org chart's): the CoS, the people (equals; no heartbeat, so no wakes), and the people whose asks get
# the slow reminder and are never escalated past (Personal's slow-reminder rule). Nothing posts to or mentions Brian.
COS_ROLE = "cos-rh"
PEOPLE = ("brian", "dkliban", "ddebrito")
SLOW = ("dkliban", "ddebrito")
NO_GATE = PEOPLE + ("brians-claude",)
PROMISES_PATH = ".buzz/staff/promises.md"
ORG_PATH = ".buzz/config/org-chart.yaml"
AGENT_DIR = ".buzz/agents"
PROJECTS_PATH = "projects.yaml"


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *a, flush=True)


# ---------- The grammar (the board and the CoS tick read the same lines) ----------

ID = r"[a-z0-9][a-z0-9._-]{0,63}"
_REPO = r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}#[1-9][0-9]{0,8}"
REF = re.compile(r"\A(?:promise (?P<promise>[0-9a-f]{64}|[0-9a-f]{8})|decision (?P<decision>" + ID + r"(?:/" + ID + r")?)"
                 r"|pr (?P<pr>" + _REPO + r")|github (?P<github>" + _REPO + r")|ask (?P<ask>[0-9a-f]{64}|[0-9a-f]{8}))\Z")
# A time wait: `until <time> <reason>`, the ref being `until <time>` (parse_ref).
UNTIL = re.compile(r"\Auntil (?P<until>\d{4}-\d\d-\d\dT\d\d:\d\dZ) (?P<reason>\S(?:.{0,298}\S)?)\Z")
UNTIL_MAX_S = int(os.environ.get("UNTIL_MAX_S", str(7 * 86400)))
UNBLOCKED = re.compile(r"\Aunblocked: (?P<ref>(?:promise|decision|pr|github|until|ask) \S+)(?: .*)?\Z")
IGNORED = re.compile(r"\Aignored: (?P<id>[0-9a-f]{8})(?: .*)?\Z")
# A withdrawn block (Brian's Claude, #staff 4dbdac54 def36741, 2026-11-25): the owner or a role above it posts
# `withdrawn: <ref> [why]`, the ref exactly as an earlier, still open block of the thread wrote it (an until block's
# ref without its reason), and that block stops counting, with no `unblocked:` (it resolved nothing).
WITHDRAWN = re.compile(r"\Awithdrawn: (?P<ref>(?:promise|decision|pr|github|until|ask) \S+)(?: .*)?\Z")
PROMISE_LINE = re.compile(r"\A- owner: (?P<owner>[a-z0-9][a-z0-9-]{0,38}) \| done when: (?P<done>[^|]+?)"
                          r"(?: \| by: \d{4}-\d\d-\d\d \d\d:\d\d UTC)? \| link: (?P<channel>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                          r"[0-9a-f]{4}-[0-9a-f]{12})/(?P<thread>[0-9a-f]{64})(?: decision (?P<decision>\S+)| goal (?P<goal>\S+))?"
                          r"(?: \| check: (?P<check>[^|]+?))?\Z")
# A check (bc-verify, Brian 2026-11-16): a condition at the end of a promise line that code tests. merge-bot decides
# which lines may carry one and tests it again itself before it takes this watcher's `verified` (cluster
# images/merge-bot/changetypes.py, "Checks"); this is the watcher's own, separate test.
_CHECK_REPO = r"(?:pulp/(?:hosted-agents|pulp-service))"
CHECK = re.compile(r"\A(?:pr (?P<pr_repo>" + _CHECK_REPO + r")#(?P<pr_n>[1-9][0-9]{0,8}) merged"
                   r"|file (?P<repo>" + _CHECK_REPO + r") (?P<path>[A-Za-z0-9_.-]{1,100}(?:/[A-Za-z0-9_.-]{1,100}){0,15})"
                   r" (?P<op>contains|lacks) (?P<text>\S(?:.{0,198}\S)?))\Z")
BARE_VERIFIED = re.compile(r"\A\s*(?i:verified)(?:: ([0-9a-f]{8}|[0-9a-f]{64}))?\s*\Z")
POST_SHAPE = "`promise: done when: <result> | goal <project>/<goal>`"
FILE_MISSING = object()  # a file reader's answer for a file main does not have (the repo itself reads)


def parse_ref(text):
    """The canonical ref string and its kind and value, or None: (ref, kind, value)."""
    u = UNTIL.match(text or "")
    if u:
        return f"until {u.group('until')}", "until", u.group("until")
    m = REF.match(text or "")
    if not m:
        return None
    kind = next(k for k, v in m.groupdict().items() if v)
    return f"{kind} {m.group(kind)}", kind, m.group(kind)


def parse_check(text):
    """("pr", repo, n) or ("file", repo, path, op, text), or None when text is not a check."""
    m = CHECK.match(text or "")
    if not m:
        return None
    if m.group("pr_repo"):
        return "pr", m.group("pr_repo"), m.group("pr_n")
    if any(seg in (".", "..") for seg in m.group("path").split("/")):
        return None
    return "file", m.group("repo"), m.group("path"), m.group("op"), m.group("text")


def check_state(text, pr_state, file_text):
    """(True, how), (False, why) or (None, why: it cannot be read now) for a check. pr_state(repo, n) is the World's
    reader ("merged", "open", "closed", "missing" or None); file_text(repo, path) the file on main, FILE_MISSING or None."""
    c = parse_check(text)
    if c is None:
        return None, "not a check"
    if c[0] == "pr":
        st = pr_state(c[1], int(c[2]))
        if st is None:
            return None, f"could not read {c[1]}#{c[2]}"
        return (True, "merged") if st == "merged" else (False, st)
    body = file_text(c[1], c[2])
    if body is None:
        return None, f"could not read {c[1]} {c[2]}"
    present = body is not FILE_MISSING and any(c[4] in x for x in body.splitlines())
    if c[3] == "contains":
        return (True, f"{c[1]} {c[2]} on main holds it") if present else (False, "not there")
    return (False, "still there") if present else (True, f"{c[1]} {c[2]} on main lacks it")


def first_line(ev):
    return (ev.get("content") or "").split("\n", 1)[0].rstrip()


def promise_lines(text):
    """{thread: fields} for every promise line (the dateless shape, or the old one while it lasts)."""
    out = {}
    for line in (text or "").splitlines():
        m = PROMISE_LINE.match(line)
        if m:
            out[m.group("thread")] = m.groupdict()
    return out


def agent_key(text):
    """The 64 hex pubkey an agent.yaml names (read as YAML), or None."""
    try:
        doc = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return None
    pk = doc.get("pubkey") if isinstance(doc, dict) else None
    return pk.lower() if isinstance(pk, str) and re.fullmatch(r"[0-9a-fA-F]{64}", pk) else None


def load_org(text, agent_text=None):
    """{role: (pubkey, reports_to)} from config/org-chart.yaml (merge-bot checks its shape; this only reads it). An
    agent role (no github logins, nobody reporting to it) takes its key only from its agent.yaml
    (agent_text(role)), as merge-bot's changetypes.load_org does (2026-11-17)."""
    roles = (yaml.safe_load(text) or {}).get("roles") or {}
    above = set(_parents(roles))
    out = {}
    for r, v in roles.items():
        if not isinstance(v, dict):
            continue
        pk = str(v.get("pubkey", "") or "").lower()
        if not v.get("github") and r not in above:  # an agent role: agent.yaml is its key's source
            pk = (agent_key(agent_text(r)) if agent_text else None) or ""
        rt = v.get("reports_to")
        out[r] = (pk, list(rt) if isinstance(rt, list) else rt)
    return out


def _parents(roles):
    """Every role some role reports to (reports_to is a role or, on RH, a list of equals)."""
    for v in roles.values():
        if isinstance(v, dict):
            rt = v.get("reports_to")
            for x in (rt if isinstance(rt, list) else [rt]):
                if x:
                    yield x


def agent_home(text):
    """The home_channel uuid an agent.yaml names (read as YAML), or None."""
    try:
        doc = yaml.safe_load(text or "")
    except yaml.YAMLError:
        return None
    ch = doc.get("home_channel") if isinstance(doc, dict) else None
    return ch if isinstance(ch, str) and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", ch) else None


def load_homes(text, agent_text):
    """{role: home channel} for every agent role (as load_org decides it) whose agent.yaml names a key and a home."""
    roles = (yaml.safe_load(text) or {}).get("roles") or {}
    above = set(_parents(roles))
    out = {}
    for r, v in roles.items():
        if isinstance(v, dict) and not v.get("github") and r not in above:
            t = agent_text(r)
            if agent_key(t) and agent_home(t):
                out[r] = agent_home(t)
    return out


def agent_org(repo, homes=None, texts=None):
    """The org chart on repo's main, with each agent role's key read from its agent.yaml there. homes, when given (a
    dict), is filled with each agent role's home channel from the same files; texts, when given, with those files."""
    texts = {} if texts is None else texts

    def text(role):
        if role not in texts:
            try:
                texts[role] = gh_file(repo, f"{AGENT_DIR}/{role}/agent.yaml")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                texts[role] = None  # no such agent: the role has no key
        return texts[role]
    chart = gh_file(repo, ORG_PATH)
    org = load_org(chart, text)
    if homes is not None:
        homes.update(load_homes(chart, text))
    return org


def above(org, role):
    """Every role above role, nearest first (breadth first: RH roles may report to several equals)."""
    out, todo = [], [role]
    while todo:
        rt = org.get(todo.pop(0), (None, None))[1]
        for x in (rt if isinstance(rt, list) else [rt]):
            if x and x not in out and x != role:
                out.append(x)
                todo.append(x)
    return out


def thread_blocks(evs, thread, owner, org, watcher_pk, valid=None):
    """What a promise's thread says about its blockers, read in time order.

    open: {ref: the marker event} still waiting (no `unblocked: <ref>` from the watcher after it, nor a
    `withdrawn: <ref>` from the owner or above).
    rejected: [(marker event, why)] markers that do not count (not from the owner or above, a free text
    blocker, a bad signature), and not yet answered with an `ignored:` reply.
    last_owner, last_unblock: when the owner last posted here, and when the watcher last unblocked it (0 if never).
    valid(ev) checks the id and signature; the board and the tick pass None and trust the relay.
    """
    allowed = {org[r][0]: r for r in [owner] + above(org, owner) if r in org}
    owner_pk = org.get(owner, ("",))[0]
    evs = sorted((e for e in evs if e.get("id") != thread), key=lambda e: (int(e.get("created_at") or 0), e.get("id", "")))
    ok = (lambda e: True) if valid is None else valid
    ignored = {m.group("id") for e in evs if e.get("pubkey") == watcher_pk and ok(e)
               for m in [IGNORED.match(first_line(e))] if m}
    out = {"open": {}, "rejected": [], "last_owner": 0, "last_unblock": 0}
    for e in evs:
        pk, at, first = e.get("pubkey"), int(e.get("created_at") or 0), first_line(e)
        if pk == watcher_pk and not ok(e):
            continue  # a forged post with this watcher's key counts for nothing
        if pk == owner_pk and ok(e):  # one with the owner's key is not movement (a marker in it is rejected below)
            out["last_owner"] = max(out["last_owner"], at)
        if pk == watcher_pk:
            m = UNBLOCKED.match(first)
            if m:
                out["open"].pop(m.group("ref"), None)
                out["last_unblock"] = max(out["last_unblock"], at)
            continue
        if str(e.get("id", ""))[:8] in ignored:
            continue
        if first.startswith("withdrawn:"):
            w = WITHDRAWN.match(first)
            if valid is not None and not valid(e):
                why = "its signature does not check"
            elif pk not in allowed:
                why = f"only {owner} or a role above it ({', '.join(above(org, owner)) or 'none'}) can withdraw a block on this promise"
            elif w is None:
                why = ("a withdrawal is exactly `withdrawn: <ref> [why]`, the ref as the open block wrote it (promise <id>, "
                       "decision <id>, pr <org>/<repo>#<n>, github <org>/<repo>#<n>, ask <id> or until <YYYY-MM-DDTHH:MMZ>)")
            elif w.group("ref") not in out["open"]:
                why = (f"no open block `{w.group('ref')}` in this thread to withdraw (open: "
                       f"{', '.join(f'`{r}`' for r in out['open']) or 'none'})")
            else:
                why = None
                out["open"].pop(w.group("ref"))
            if why:
                out["rejected"].append((e, why))
            continue
        if not first.startswith("blocked:"):
            continue
        ref = parse_ref(first[len("blocked: "):]) if first.startswith("blocked: ") else None
        if valid is not None and not valid(e):
            why = "its signature does not check"
        elif pk not in allowed:
            why = f"only {owner} or a role above it ({', '.join(above(org, owner)) or 'none'}) can block this promise"
        elif ref is None:
            why = ("a blocker is exactly `blocked: <ref>`, the ref one of promise <thread id>, decision <board id>, "
                   "pr <org>/<repo>#<n>, github <org>/<repo>#<n>, ask <ask post id> or until <YYYY-MM-DDTHH:MMZ> <reason>; free text is "
                   "refused, so make an outside event a board decision or someone's promise first")
        else:
            why = None
        if why:
            out["rejected"].append((e, why))
        else:
            out["open"].setdefault(ref[0], e)
    return out


# ---------- Signatures (BIP340, verify only; the same arithmetic as merge-bot) ----------

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    if p1[0] == p2[0] and p1[1] != p2[1]:
        return None
    if p1 == p2:
        lam = (3 * p1[0] * p1[0] * pow(2 * p1[1], _P - 2, _P)) % _P
    else:
        lam = ((p2[1] - p1[1]) * pow(p2[0] - p1[0], _P - 2, _P)) % _P
    x = (lam * lam - p1[0] - p2[0]) % _P
    return (x, (lam * (p1[0] - x) - p1[1]) % _P)


def _mul(p, k):
    r = None
    for i in range(256):
        if (k >> i) & 1:
            r = _add(r, p)
        p = _add(p, p)
    return r


def _lift_x(x):
    if x >= _P:
        return None
    y_sq = (pow(x, 3, _P) + 7) % _P
    y = pow(y_sq, (_P + 1) // 4, _P)
    if pow(y, 2, _P) != y_sq:
        return None
    return (x, y if y % 2 == 0 else _P - y)


def _tagged(tag, msg):
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + msg).digest()


def schnorr_verify(msg, pubkey, sig):
    if len(msg) != 32 or len(pubkey) != 32 or len(sig) != 64:
        return False
    p = _lift_x(int.from_bytes(pubkey, "big"))
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if p is None or r >= _P or s >= _N:
        return False
    e = int.from_bytes(_tagged("BIP0340/challenge", sig[:32] + pubkey + msg), "big") % _N
    big_r = _add(_mul(_G, s), _mul(p, _N - e))
    return big_r is not None and big_r[1] % 2 == 0 and big_r[0] == r


def event_id(ev):
    ser = json.dumps([0, ev["pubkey"], ev["created_at"], ev["kind"], ev["tags"], ev["content"]],
                     separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(ser.encode()).hexdigest()


def verify_event(ev):
    try:
        eid = event_id(ev)
        return eid == ev.get("id") and schnorr_verify(bytes.fromhex(eid), bytes.fromhex(ev["pubkey"]), bytes.fromhex(ev["sig"]))
    except (KeyError, TypeError, ValueError):
        return False


# ---------- Resolution ----------

def board_ids(projects):
    """{id: state} for every decision id and project/goal id in projects.yaml: "open", or "done" for a goal whose
    stage is done. A decision id that appears twice stays open while any copy is there."""
    out = {}
    for p in (projects or {}).get("projects") or []:
        if not isinstance(p, dict):
            continue
        for d in p.get("decisions") or []:
            if isinstance(d, dict) and d.get("id"):
                out[str(d["id"])] = "open"
        for g in p.get("goals") or []:
            if not isinstance(g, dict) or not g.get("id"):
                continue
            out[f"{p.get('id')}/{g['id']}"] = "done" if g.get("stage") == "done" else "open"
            for d in g.get("decisions") or []:
                if isinstance(d, dict) and d.get("id"):
                    out[str(d["id"])] = "open"
    return out


class World:
    """What a pass reads: the open promise lines, the org chart, the board, and readers for the past and for PRs.
    Tests build one by hand."""

    def __init__(self, lines, org, board, lines_at=None, board_at=None, pr_state=None, github_state=None, check_state=None,
                 homes=None, now=None, asks=None, ci_state=None):
        self.lines, self.org, self.board = lines, org, board
        self.now = now or time.time  # the clock until refs read
        self.homes = homes or {}  # {agent role: its home channel}
        self.check_state = check_state or (lambda text: (None, "no check reader"))
        self.lines_at = lines_at or (lambda ts: {})
        self.board_at = board_at or (lambda ts: {})
        self.pr_state = pr_state or (lambda repo, n: None)
        self.github_state = github_state
        self.asks = asks if asks is not None else {}  # {ask post id: ask_state()} for the asks of the last STOP_WINDOW_S
        self.ci_state = ci_state or (lambda repo, sha: None)  # GitHub statuses and check runs of a commit, or None


def find_line(lines, ident):
    hits = [t for t in lines if t.startswith(ident)]
    return hits[0] if len(hits) == 1 else None


def resolve(world, kind, value, waiting, marker_at):
    """(state, text): ("open", None) while it still blocks, ("resolved", how), ("invalid", why) for a ref that
    never pointed at anything, or ("unknown", why) when it cannot be read now (the next pass tries again)."""
    if kind == "promise":
        t = find_line(world.lines, value)
        if t:
            if t == waiting:
                return "invalid", "a promise cannot wait on itself"
            if world.lines[t]["owner"] in PEOPLE:
                return "invalid", "an ask for a person is an ask (`blocked: ask <id>`), never a promise of theirs"
            return "open", None
        try:
            old = world.lines_at(marker_at)
        except (OSError, ValueError) as e:
            return "unknown", f"{PROMISES_PATH} history unreadable now: {str(e)[:120]}"
        if find_line(old, value):
            return "resolved", f"closed: promise {value[:8]} left {PROMISES_PATH}, verified in its thread"
        return "invalid", f"no open promise {value} in {PROMISES_PATH}"
    if kind == "decision" and not BOARD_REPO:
        return "invalid", "RH has no board: block on an ask (`blocked: ask <id>`), a PR or a time instead"
    if kind == "decision":
        state = world.board.get(value)
        if state == "open":
            return "open", None
        if state == "done":
            return "resolved", f"done: goal {value} is at stage done in {BOARD_REPO} {PROJECTS_PATH}"
        if value in world.board_at(marker_at):
            return "resolved", f"closed: {value} left {BOARD_REPO} {PROJECTS_PATH}"
        return "invalid", f"no decision or goal {value} in {BOARD_REPO} {PROJECTS_PATH}"
    if kind in ("pr", "github"):
        if kind == "github" and world.github_state is None:
            return "invalid", "github refs are not enabled on this watcher (it has no internet egress)"
        repo, n = value.rsplit("#", 1)
        st = (world.pr_state if kind == "pr" else world.github_state)(repo, int(n))
        if st is None:
            return "unknown", f"could not read {value}"
        if st == "missing":
            return "invalid", f"no PR {value} (or this watcher cannot read it)"
        if st == "merged":
            return "resolved", "merged"
        if st == "closed":
            return "resolved", "closed without merging"
        return "open", None
    if kind == "until":
        try:
            at = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%MZ").replace(tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            return "invalid", f"{value} is not a time"
        if at <= marker_at:
            return "invalid", "the time of an until block must be after the post"
        if at > marker_at + UNTIL_MAX_S:
            return "invalid", f"an until block waits at most {UNTIL_MAX_S // 86400} days from its post"
        if world.now() >= at:
            return "resolved", "time passed"
        return "open", None
    if kind == "ask":
        hits = {id(a): a for i, a in world.asks.items() if i.startswith(value)}  # a repeated ask maps to its first
        if not hits and world.now() - marker_at > STOP_WINDOW_S:  # never read in a whole window: tell the owner
            return "invalid", (f"no ask {value} read in the {STOP_WINDOW_S // 86400} days since this block (a typo, an ask "
                               f"too old to read, or one in a channel this watcher does not read); block on something else")
        if not hits:  # a read error, the page cap, an old ask or a channel not read: try again next pass
            return "unknown", (f"no ask {value} read this pass (a `Waiting on <name>:` post from a role on the org chart, "
                               f"in the last {STOP_WINDOW_S // 86400} days, in a channel this watcher reads)")
        if len(hits) > 1:
            return "invalid", f"ask {value} names more than one ask"
        a = next(iter(hits.values()))
        if a["answered"]:
            return "resolved", f"answered by {a['answered']}"
        return "open", None
    if kind == "ci":
        repo, sha = value.split(" ", 1)
        st = world.ci_state(repo, sha)
        if st is None:
            return "unknown", f"could not read the status of {repo} {sha[:8]}"
        if st == "missing":
            return "invalid", f"no commit {sha} in {repo} (or this watcher cannot read it)"
        if st == "pending":
            return "open", None
        return "resolved", f"CI finished: {st}"
    if kind == "file":
        state, how = world.check_state(value)
        if state is None:
            return "unknown", how
        return ("resolved", how) if state else ("open", None)
    return "invalid", "unknown ref kind"


def waits_on_itself(world, states, thread):
    """True when the promise in thread waits, through the promise refs of its blockers, on itself."""
    stack, seen = [thread], set()
    while stack:
        for ref in (states.get(stack.pop()) or {}).get("open", {}):
            kind, value = ref.split(" ", 1)
            t = find_line(world.lines, value) if kind == "promise" else None
            if t == thread:
                return True
            if t and t not in seen:
                seen.add(t)
                stack.append(t)
    return False


def plan(world, threads, watcher_pk, valid=verify_event):
    """[(channel, thread, marker id, mention pubkey or None, text)]: every reply a pass would post. threads:
    {thread: events} for the open promises whose threads this identity can read."""
    states, out = {}, []
    for t, evs in threads.items():
        line = world.lines[t]
        states[t] = thread_blocks(evs, t, line["owner"], world.org, watcher_pk, valid)
    for t, st in states.items():
        line = world.lines[t]
        for e, why in st["rejected"]:
            out.append((line["channel"], t, e["id"], None, f"ignored: {e['id'][:8]} {why}"))
        for ref, e in st["open"].items():
            kind, value = ref.split(" ", 1)
            state, text = resolve(world, kind, value, t, int(e.get("created_at") or 0))
            if state == "open" and kind == "promise" and waits_on_itself(world, states, t):
                state, text = "invalid", "this promise would wait on itself through the promises it is blocked on"
            if state == "invalid":
                out.append((line["channel"], t, e["id"], None, f"ignored: {e['id'][:8]} {text}"))
            elif state == "resolved":
                owner = line["owner"]
                pk = mention_key(world, owner)
                out.append((line["channel"], t, e["id"], pk,
                            f"unblocked: {ref} {text}\n{owner}: what this promise waited on has resolved, so it is open "
                            f"again. Work it now until it is done or blocked."))
            elif state == "unknown":
                log(f"thread {t[:8]}: {ref}: {text}")
    for t, evs in threads.items():
        line = world.lines[t]
        if not line.get("check") or any(e.get("pubkey") == watcher_pk and BARE_VERIFIED.match(e.get("content") or "")
                                        and (valid is None or valid(e)) for e in evs if e.get("id") != t):
            continue
        state, how = world.check_state(line["check"])
        if state is None:
            log(f"thread {t[:8]}: check {line['check']}: {how}")
        if state is not True:
            continue
        owner = line["owner"]
        pk = mention_key(world, owner)
        out.append((line["channel"], t, "check", pk, "verified"))
        # The note asks the owner for the removal PR, so it mentions the owner too (Brian, 2026-11-18,
        # watcher-wakes-how); notes that ask for nothing (ignored:) still mention no one.
        out.append((line["channel"], t, "check-note", pk,
                    f"checked: {line['check']} holds ({how})\n{owner}: the check on this promise holds, so promise-watcher "
                    f"verified it above. merge-bot tests the check again itself when the PR that removes the line "
                    f"from {PROMISES_PATH} arrives; open that PR now."))
    return out


def owner_wakes(world, threads, watcher_pk, valid=verify_event):
    """{role: [wake]} for every role on the org chart but Brian and Brian's Claude (who have no gate): the promise
    events its heartbeat gate should wake it for. A wake is this watcher's newest `unblocked:` in an open promise's
    thread, when nothing else still blocks the promise, or its bare `verified` on a line with a check, in either case
    newer than the owner's last post there (its pod's restart notices do not count: owner_moved). Its id is that post's, so promise-check stamps it and wakes once."""
    out = {r: [] for r in world.org if r not in NO_GATE}
    for t, evs in sorted(threads.items()):
        line = world.lines[t]
        owner = line["owner"]
        if owner not in out:
            continue
        st = thread_blocks(evs, t, owner, world.org, watcher_pk, valid)
        last_owner = owner_moved(evs, t, world.org.get(owner, ("",))[0])
        mine = sorted((e for e in evs if e.get("pubkey") == watcher_pk and e.get("id") != t and (valid is None or valid(e))),
                      key=lambda e: (int(e.get("created_at") or 0), e.get("id", "")))
        unblocks = [(e, m) for e in mine for m in [UNBLOCKED.match(first_line(e))] if m]
        if unblocks and not st["open"]:
            e, m = unblocks[-1]
            if int(e.get("created_at") or 0) > last_owner:
                out[owner].append({"id": e["id"], "kind": "unblocked", "thread": t, "channel": line["channel"],
                                   "ref": m.group("ref")})
        verified = [e for e in mine if BARE_VERIFIED.match(e.get("content") or "")]
        if line.get("check") and verified and int(verified[-1].get("created_at") or 0) > last_owner:
            out[owner].append({"id": verified[-1]["id"], "kind": "check", "thread": t, "channel": line["channel"],
                               "ref": line["check"]})
    return out


# What an agent's pod posts in its active threads on a restart (agents base-image agent-prestop, and the "Back."
# after it; cos-pending skips the same two). They are no sign the owner picked a promise up.
RESTART_NOTICES = {"Restarting now. Back in a few minutes; anything sent meanwhile is picked up when I return.", "Back."}


def owner_moved(evs, thread, owner_pk):
    """When the owner last posted in the thread, its restart notices left out (0 if never)."""
    return max([int(e.get("created_at") or 0) for e in evs if e.get("pubkey") == owner_pk and e.get("id") != thread
                and (e.get("content") or "").strip() not in RESTART_NOTICES] or [0])


def wakes_data(wakes, cos):
    """The ConfigMap data for one target: cos.json alone for the CoS's, every other role's file for the agents'."""
    return {f"{r}.json": json.dumps({"owner": r, "wakes": w}, sort_keys=True)
            for r, w in sorted(wakes.items()) if (r == COS_ROLE) == cos}


# ---------- Waits and asks (the fifth job; Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops) ----------
#
# A wait (C1): a top level post in the owner's own home channel (the CoS's: #staff), signed by the owner, whose first
# line is `wait: <ref> | then: <next step>`. The ref is any blocked: ref, an until without a reason, `ci <org>/<repo>
# <40 hex sha>` (the commit's GitHub statuses and check runs leave pending) or `file <repo> <path> contains|lacks <text>` (a
# check's grammar). When it resolves, or after WAIT_MAX_S, the watcher replies `woke: <ref> <how>` in the wait's
# thread, and the owner's wakes file lists it until the owner posts there. The owner's `withdrawn:` reply cancels it.
#
# An ask (A2, A3): a post (top level or a reply) whose first line is `Waiting on <name>: <decision>`, after any
# leading @mentions (ask-brian's shape), from a role on the org chart, made after ASKS_SINCE. Its decider is the role
# its name says (Brian, Brian's Claude, cos-rh, Dennis, Decko, PulpBot), else the first key it mentions that is a role on the
# org chart. It is answered when the decider, a role it was escalated to, Brian or Brian's Claude posts in its thread
# after it. Unanswered, the watcher replies `reminder: ask <id8> ...` mentioning the decider at ASK_REMIND_S
# (Dennis and Decko: ASK_REMIND_SLOW_S; Brian: no reminder), and `escalated: ask <id8> ...` mentioning the role above the decider at
# ASK_ESCALATE_S (never to or past a person: Brian, Dennis and Decko are equals at the top).
# Timers count from the later of created_at and first read; a repeat before the answer is the same ask. A decider or escalation target with a heartbeat gate gets an `asked`
# wake for each of these; the asker gets an `answered` wake once the answer is there.

STOP_WINDOW_S = int(os.environ.get("STOP_WINDOW_S", str(8 * 86400)))
WAIT_MAX_S = UNTIL_MAX_S
ASKS_SINCE = int(os.environ.get("ASKS_SINCE", "0"))  # asks before this unix time get no timers (none at the deploy)
ASK_REMIND_S = int(os.environ.get("ASK_REMIND_S", str(4 * 3600)))
ASK_REMIND_SLOW_S = int(os.environ.get("ASK_REMIND_SLOW_S", str(24 * 3600)))
ASK_ESCALATE_S = int(os.environ.get("ASK_ESCALATE_S", str(24 * 3600)))
NAMES = {"brian": "Brian Bouterse", "brians-claude": "Brian's Claude", "cos-rh": "cos-rh", "dkliban": "Dennis",
         "ddebrito": "Decko", "pulpbot": "PulpBot"}
DECIDER_NAMES = {"brian": "brian", "brian bouterse": "brian", "brian's claude": "brians-claude", "cos-rh": "cos-rh",
                 "cos": "cos-rh", "dennis": "dkliban", "dennis kliban": "dkliban", "dkliban": "dkliban", "decko": "ddebrito",
                 "decko de brito": "ddebrito", "ddebrito": "ddebrito", "pulpbot": "pulpbot"}
WAIT_POST = re.compile(r"\Await: (?P<ref>\S(?:[^|]{0,298}\S)?) \| then: (?P<then>[^\x00-\x1f\x7f<>`|\s]"
                       r"(?:[^\x00-\x1f\x7f<>`|]{0,298}[^\x00-\x1f\x7f<>`|\s])?)\Z")
WAIT_SHAPE = "`wait: <ref> | then: <next step>`"
_SEG = r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}"  # a repo path segment: never "." or "..", nothing starting with a dot
EXTRA_REF = re.compile(r"\A(?:ci (?P<ci>" + _SEG + "/" + _SEG + r" [0-9a-f]{40})"
                       r"|until (?P<until>\d{4}-\d\d-\d\dT\d\d:\d\dZ))\Z")
ASK_POST = re.compile(r"\A(?:@[^@\n]{1,40}? )*Waiting on (?P<name>[^:\n]{1,60}): \S")
WOKE = re.compile(r"\Awoke: ")
ASK_STEP = re.compile(r"\A(?P<step>reminder|escalated): ask (?P<id>[0-9a-f]{8}) ")


def parse_wait_ref(text):
    """(ref, kind, value) for a wait's ref, or None."""
    r = parse_ref(text)
    if r:
        return r
    m = EXTRA_REF.match(text or "")
    if m:
        kind = "ci" if m.group("ci") else "until"
        return f"{kind} {m.group(kind)}", kind, m.group(kind)
    if (text or "").startswith("file ") and parse_check(text):
        return text, "file", text
    return None


def _at(e):
    return int(e.get("created_at") or 0)


def _sorted(evs, root):
    return sorted((e for e in evs if e.get("id") != root), key=lambda e: (_at(e), e.get("id", "")))


def thread_root(ev):
    """The root of the thread a post is in: its root e tag, else its first e tag, else itself."""
    es = [t for t in ev.get("tags") or [] if isinstance(t, list) and len(t) >= 2 and t[0] == "e"]
    root = next((t[1] for t in es if len(t) >= 4 and t[3] == "root"), None)
    return root or (es[0][1] if es else ev.get("id"))


def wait_plan(world, waits, watcher_pk, valid=verify_event):
    """(posts, wakes) for the waits: posts [(channel, thread, marker id, mention pubkey or None, text)] as plan()'s,
    wakes {role: [wake]}. waits: [(post, owner role, channel, thread events)]."""
    posts, wakes = [], {}
    now = world.now()
    for p, owner, ch, evs in waits:
        if valid is not None and not valid(p):
            continue
        m = WAIT_POST.match(first_line(p))
        owner_pk = world.org.get(owner, ("",))[0]
        evs = _sorted(evs, p["id"])
        mine = [e for e in evs if e.get("pubkey") == watcher_pk and (valid is None or valid(e))]
        woke = [e for e in mine if WOKE.match(first_line(e))]
        if woke:
            if _at(woke[-1]) > owner_moved(evs, p["id"], owner_pk):
                ref = first_line(woke[-1])[len("woke: "):][:200]
                wake = {"id": woke[-1]["id"], "kind": "wait", "thread": p["id"], "channel": ch, "ref": ref}
                if m:
                    wake["then"] = m.group("then")
                wakes.setdefault(owner, []).append(wake)
            continue
        if any(IGNORED.match(first_line(e)) and first_line(e)[9:17] == p["id"][:8] for e in mine):
            continue
        if any(e.get("pubkey") == owner_pk and first_line(e).startswith("withdrawn:") and (valid is None or valid(e))
               for e in evs):
            continue
        ref = parse_wait_ref(m.group("ref")) if m else None
        if ref is None:
            posts.append((ch, p["id"], p["id"], None,
                          f"ignored: {p['id'][:8]} a wait is exactly {WAIT_SHAPE}, the ref one of promise <id>, decision <id>, "
                          f"pr <org>/<repo>#<n>, ask <id>, ci <org>/<repo> <40 hex sha>, until <YYYY-MM-DDTHH:MMZ> or "
                          f"file <repo> <path> contains|lacks <text>, and the step at most 300 characters on one line"))
            continue
        state, how = resolve(world, ref[1], ref[2], None, _at(p))
        if state == "open" and now >= _at(p) + WAIT_MAX_S:
            state, how = "resolved", f"timed out: nothing resolved it in {WAIT_MAX_S // 86400} days"
        if state == "invalid":
            posts.append((ch, p["id"], p["id"], None, f"ignored: {p['id'][:8]} {how}"))
        elif state == "resolved":
            posts.append((ch, p["id"], "woke", owner_pk or None,
                          f"woke: {ref[0]} {how}\n{owner}: what this wait was for has happened, so take the step it "
                          f"named now: {m.group('then')}"))
        elif state == "unknown":
            log(f"wait {p['id'][:8]}: {ref[0]}: {how}")
    return posts, wakes


def ask_decider(world, ask):
    """The decider's role (an org chart role), or None when the ask names none this watcher knows."""
    m = ASK_POST.match(first_line(ask))
    named = DECIDER_NAMES.get(m.group("name").strip().lower()) if m else None
    if named:  # "Waiting on Brian:" that also mentions Brian's Claude is still Brian's
        return named
    keys = {pk: r for r, (pk, _) in world.org.items() if pk}
    for t in ask.get("tags") or []:
        if isinstance(t, list) and len(t) >= 2 and t[0] == "p" and t[1] in keys:
            return keys[t[1]]
    return None


def ask_state(world, ask, asker, evs, watcher_pk, valid=verify_event, seen=None):
    """An ask's state from its thread: decider, the escalations so far and who answered (None while open). Its timers
    count from the later of its created_at and seen (when this watcher first read it), so a backdated ask skips none."""
    decider = ask_decider(world, ask)
    keys = {pk: r for r, (pk, _) in world.org.items() if pk}
    steps = {"reminder": None, "escalated": None}
    targets = {decider, "brians-claude", *PEOPLE}
    answered = answer = None
    asker_pk = world.org.get(asker, ("",))[0]
    ordered = _sorted(evs, thread_root(ask))
    for e in ordered:
        if _at(e) < _at(ask) or e.get("id") == ask.get("id"):
            continue
        if e.get("pubkey") == watcher_pk:
            s = ASK_STEP.match(first_line(e))
            if s and s.group("id") == ask["id"][:8] and (valid is None or valid(e)):
                steps[s.group("step")] = steps[s.group("step")] or e
                if s.group("step") == "escalated":
                    targets.add(escalation_target(world, decider))
            continue
        role = keys.get(e.get("pubkey"))
        if (role in targets and role != asker and (e.get("content") or "").strip() not in RESTART_NOTICES
                and (valid is None or valid(e))):
            answered, answer = role, e
            break
    asker_last = owner_moved([e for e in ordered if answer is not None and _at(e) >= _at(answer)], None, asker_pk)
    return {"id": ask["id"], "asker": asker, "decider": decider, "posted": _at(ask), "at": max(_at(ask), seen or 0), "answered": answered,
            "answer": answer, "asker_last": asker_last, "steps": steps}


def escalation_target(world, decider):
    """The role an ask to decider escalates to: the next role up the org chart; never to or past a person
    (PEOPLE)."""
    if decider is None or decider in PEOPLE:
        return None
    up = above(world.org, decider)
    return up[0] if up and up[0] not in PEOPLE else None


def ask_plan(world, asks, watcher_pk):
    """(posts, wakes) for the asks: asks [(ask post, asker role, channel, ask_state)]."""
    posts, wakes = [], {}
    now = world.now()
    for ask, asker, ch, st in asks:
        decider, root, id8 = st["decider"], thread_root(ask), ask["id"][:8]
        if decider is None or decider == asker or st.get("posted", st["at"]) < ASKS_SINCE:
            continue
        if st["answered"]:
            a = st["answer"]
            if a is not None and asker in world.org and _at(a) > st["asker_last"]:
                    wakes.setdefault(asker, []).append({"id": a["id"], "kind": "answered", "thread": root, "channel": ch,
                                                        "ref": f"ask {id8} answered by {NAMES.get(st['answered'], st['answered'])}"})
            continue
        name = NAMES.get(decider, decider)
        dpk = world.org.get(decider, ("",))[0]
        age = now - st["at"]
        newest = ask
        remind_at = ASK_REMIND_SLOW_S if decider in SLOW else ASK_REMIND_S
        if decider == "brian":  # every ask for Brian goes on the board, never a mention or a post to him
            pass
        elif st["steps"]["reminder"] is None and age >= remind_at:
            posts.append((ch, root, f"reminder-{id8}", dpk or None,
                          f"reminder: ask {id8} to {name} has no answer\n"
                          f"{name}: {asker} has waited {int(age // 3600)} h on your answer to the ask above; answer it in this thread."))
        elif st["steps"]["reminder"] is not None:
            newest = st["steps"]["reminder"]
        target = escalation_target(world, decider)
        if target and st["steps"]["escalated"] is None and age >= ASK_ESCALATE_S:
            tname = NAMES.get(target, target)
            posts.append((ch, root, f"escalated-{id8}", world.org.get(target, ("",))[0] or None,
                          f"escalated: ask {id8} to {tname}, with no answer from {name}\n"
                          f"After {int(age // 3600)} h. "
                          f"{tname}: {asker}'s ask to {name} above has had no answer; answer it here or get it answered."))
        if st["steps"]["escalated"] is not None and target:
            wakes.setdefault(target, []).append({"id": st["steps"]["escalated"]["id"], "kind": "asked", "thread": root,
                                                 "channel": ch, "ref": f"ask {id8} from {asker}, escalated to you"})
        if decider in world.org and decider not in NO_GATE:
            wakes.setdefault(decider, []).append({"id": newest["id"], "kind": "asked", "thread": root, "channel": ch,
                                                  "ref": f"ask {id8} from {asker}"})
    return posts, wakes


def merge_wakes(base, *more):
    """base with every wake list of more added, for the roles base has a file for."""
    for m in more:
        for r, ws in m.items():
            if r in base:
                base[r].extend(ws)
    return base


def ci_state(repo, sha):
    """A commit's CI on GitHub, from its commit statuses and its check runs (Actions): "pending" while any is still
    running or nothing reported yet, "failure" if any failed, else "success"; "missing" (no such commit, or unreadable
    here), or None when it cannot be read now."""
    try:
        st = gh(f"/repos/{repo}/commits/{sha}/status")
        runs = (gh(f"/repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}).get("check_runs") or []
    except urllib.error.HTTPError as e:
        return "missing" if e.code in (404, 422) else None
    except (OSError, ValueError):
        return None
    states = [x.get("state") for x in st.get("statuses") or []]
    states += ["pending" if r.get("status") != "completed" else
               ("failure" if r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required") else "success")
               for r in runs]
    if not states or "pending" in states:
        return "pending"
    return "failure" if any(x in ("failure", "error") for x in states) else "success"


_ASK_SEEN = {}  # ask post id -> when this process first read it (None: read on its first pass)
_ASK_PASSES = [0]


def ask_seen(e, now):
    """When this watcher first read the ask, or None for an ask its first pass read (the process before it read
    those; with no state kept across restarts, their created_at is trusted). Every later sighting is clamped."""
    if e["id"] not in _ASK_SEEN:
        _ASK_SEEN[e["id"]] = now if _ASK_PASSES[0] else None
    return _ASK_SEEN[e["id"]]


def dedupe_asks(asks):
    """(asks, states): one ask per asker, decider and thread while it is open (a repeated `Waiting on X:` there is
    the same ask; one after the answer is a new one). asks [(post, asker, channel, ask_state)] in, the first of each
    out; states {every ask's id: its first's state}, so `ask <id>` on a repeat resolves with the first."""
    out, states, open_ = [], {}, {}
    for a in sorted(asks, key=lambda a: (_at(a[0]), a[0]["id"])):
        e, role, _, st = a
        key = (role, st["decider"], thread_root(e))
        first = open_.get(key)
        if first is not None and (first[3]["answer"] is None or _at(first[3]["answer"]) > _at(e)):
            states[e["id"]] = first[3]
            continue
        open_[key] = a
        out.append(a)
        states[e["id"]] = st
    return out, states


def stop_read(world, now, watcher_pk, valid=verify_event):
    """(waits, asks, states): every wait [(post, owner, channel, thread events)] and ask [(post, asker, channel,
    ask_state)], one per open ask (dedupe_asks), in the agents' home channels and CHANNELS over the last STOP_WINDOW_S,
    with their threads; states {ask id: ask_state} for `ask <id>` refs, repeats included."""
    home_of = {ch: r for r, ch in world.homes.items()}
    keys = {pk: r for r, (pk, _) in world.org.items() if pk}
    waits, asks, threads = [], [], {}

    def thread(ch, root):
        if root not in threads:
            t = buzz("messages", "thread", "--channel", ch, "--event", root, "--limit", "1000")
            threads[root] = t if isinstance(t, list) else []
        return threads[root]
    for ch in sorted(set(home_of) | set(CHANNELS)):
        try:
            evs = channel_posts(ch, now - STOP_WINDOW_S)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            log(f"stops {ch[:8]}: {str(e)[:200]}")
            continue
        for e in evs:
            f, role = first_line(e), keys.get(e.get("pubkey"))
            if role is None or not e.get("id"):
                continue
            try:
                if f.startswith("wait:") and top_level(e) and (home_of.get(ch) == role or (ch in CHANNELS and role == COS_ROLE)):
                    waits.append((e, role, ch, thread(ch, e["id"])))
                elif ASK_POST.match(f) and (valid is None or valid(e)):
                    asks.append((e, role, ch, None))
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as x:
                log(f"stops {e['id'][:8]}: {str(x)[:200]}")
    out = []
    for e, role, ch, _ in asks:
        try:
            evs = thread(ch, thread_root(e))
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as x:
            log(f"ask {e['id'][:8]}: {str(x)[:200]}")
            continue
        out.append((e, role, ch, ask_state(world, e, role, evs, watcher_pk, valid, seen=ask_seen(e, now))))
    _ASK_PASSES[0] += 1
    out, states = dedupe_asks(out)
    return waits, out, states


# ---------- Event shapes ----------

def channel_of(ev):
    return next((t[1] for t in ev.get("tags") or [] if isinstance(t, list) and len(t) >= 2 and t[0] == "h"), None)


def top_level(ev):
    return ev.get("kind") == 9 and not any(isinstance(t, list) and t[:1] == ["e"] for t in ev.get("tags") or [])


# ---------- IO ----------

def token():
    """The token in TOKEN_FILE, or "" (the default: anonymous reads)."""
    if not TOKEN_FILE:
        return ""
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip()
    except OSError:
        return ""


_ETAG = {}  # url -> (etag, body): a 304 answers from here (it still spends a call)
_LIMITED = {"until": 0}  # no API reads before this unix time (the rate limit's reset)
_API_CALLS = []  # when each API call of the last hour went out


class BudgetSpent(OSError):
    """This hour's API_BUDGET is spent: the read did not go out (callers read it as unknown, not missing)."""


def api_budget_left(now=None):
    now = time.time() if now is None else now
    _API_CALLS[:] = [t for t in _API_CALLS if now - t < 3600]
    return API_BUDGET - len(_API_CALLS)


def _get(url, accept):
    """GET url: conditional on its last ETag, served from _ETAG on a 304."""
    if url.startswith(GITHUB_API):
        if time.time() < _LIMITED["until"]:
            raise BudgetSpent(f"GitHub API rate limited until {_LIMITED['until']}")
        if api_budget_left() <= 0:
            raise BudgetSpent(f"API budget of {API_BUDGET} calls an hour spent")
        _API_CALLS.append(time.time())
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "promise-watcher-rh"}
    tok = token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    if url in _ETAG:
        headers["If-None-Match"] = _ETAG[url][0]
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode()
            if r.headers.get("ETag"):
                _ETAG[url] = (r.headers["ETag"], body)
            return body
    except urllib.error.HTTPError as e:
        if e.code == 304 and url in _ETAG:
            return _ETAG[url][1]
        if e.code in (403, 429) and e.headers and e.headers.get("X-RateLimit-Remaining") == "0":
            _LIMITED["until"] = int(e.headers.get("X-RateLimit-Reset") or time.time() + 900)
            log(f"GitHub API rate limited until {_LIMITED['until']}")
        raise


def _gh_req(path, accept="application/vnd.github+json"):
    return _get(GITHUB_API + path, accept)


def gh(path, raw=False):
    """A GitHub API read (JSON, or the body as text with raw)."""
    body = _gh_req(path)
    return body if raw else json.loads(body)


def gh_file(repo, path, ref="main"):
    """The file's text at ref, from raw.githubusercontent.com (no API rate limit); an HTTPError 404 when it is not
    there."""
    return _get(f"{GITHUB_RAW}/{repo}/{urllib.parse.quote(ref)}/{urllib.parse.quote(path)}", "text/plain")


_AT = {}


def file_at(repo, path, ts):
    """The file as main last changed it before ts (the newest commit touching it then), or "" if none."""
    until = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cs = gh(f"/repos/{repo}/commits?sha=main&path={urllib.parse.quote(path)}&until={until}&per_page=1")
    if not cs:
        return ""
    sha = cs[0]["sha"]
    if (repo, path, sha) not in _AT:
        _AT[(repo, path, sha)] = gh_file(repo, path, sha)
    return _AT[(repo, path, sha)]


def pr_state(repo, n):
    """"merged", "closed", "open", "missing" or None (unreadable now) for a GitHub PR."""
    try:
        pr = gh(f"/repos/{repo}/pulls/{n}")
    except urllib.error.HTTPError as e:
        return "missing" if e.code == 404 else None
    except (OSError, ValueError):
        return None
    return "merged" if pr.get("merged_at") else "closed" if pr.get("state") == "closed" else "open"


github_state = pr_state


def file_text(repo, path):
    """The file on the repo's main, FILE_MISSING when main has none (and the repo reads), None when unreadable."""
    try:
        return gh_file(repo, path)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return None
    except (OSError, ValueError):
        return None
    try:
        gh(f"/repos/{repo}")
        return FILE_MISSING
    except (OSError, ValueError):
        return None


def buzz_env():
    with open(NSEC_FILE) as f:
        nsec = f.read().strip()
    with open(TAG_FILE) as f:
        tag = f.read().strip()
    return {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "BUZZ_RELAY_URL": RELAY, "BUZZ_PRIVATE_KEY": nsec, "BUZZ_AUTH_TAG": tag}


def buzz(*args):
    p = subprocess.run([BUZZ, *args], env=buzz_env(), capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise RuntimeError(f"buzz {args[0]} {args[1]}: exit {p.returncode}: {p.stderr.strip()[:200]}")
    return json.loads(p.stdout or "null", strict=False)


_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_polymod(values):
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _nsec_bytes(s):
    """The 32 key bytes of a bech32 nsec, checksum checked; ValueError on anything else."""
    s = s.lower()
    if not s.startswith("nsec1") or any(c not in _BECH32 for c in s[5:]):
        raise ValueError("not an nsec")
    data = [_BECH32.index(c) for c in s[5:]]
    hrp = [ord(c) >> 5 for c in "nsec"] + [0] + [ord(c) & 31 for c in "nsec"]
    if len(data) < 7 or _bech32_polymod(hrp + data) != 1:
        raise ValueError("bad nsec checksum")
    acc = bits = 0
    out = bytearray()
    for v in data[:-6]:
        acc = (acc << 5) | v
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 255)
    return bytes(out)


def secret_key(raw):
    """The secret key as an int from the key file's text: 64 hex or a bech32 nsec (the Vault secret holds an nsec,
    as buzz-acp and the buzz CLI accept). A bad key is a SystemExit whose message never contains the value: the
    old int(raw, 16) put the whole nsec into the crash traceback, and so into the pod log, on every restart."""
    try:
        key = _nsec_bytes(raw) if raw.lower().startswith("nsec1") else bytes.fromhex(raw)
        sk = int.from_bytes(key, "big")
        if len(key) != 32 or not 0 < sk < _N:
            raise ValueError
    except ValueError:
        raise SystemExit(f"promise-watcher-rh: {NSEC_FILE} holds no valid key (64 hex or an nsec)") from None
    return sk


def my_pubkey():
    """The watcher's own pubkey, from its key (never printed)."""
    with open(NSEC_FILE) as f:
        raw = f.read().strip()
    return _mul(_G, secret_key(raw))[0].to_bytes(32, "big").hex()


def people_dropped(lines, org, warn=False):
    """lines without the ones a person owns: a person's line is invalid (an ask for a person is an ask, never a
    promise of theirs), so this watcher never answers it and never mentions a person for it."""
    out = {}
    for t, line in lines.items():
        if line["owner"] in PEOPLE:
            if warn:
                log(f"promise {t[:8]}: owned by {line['owner']}, a person: invalid, left alone")
            continue
        out[t] = line
    return out


def mention_key(world, role):
    """The key a post may mention for role: never a person's (Brian, Dennis, Decko), whoever owns the line."""
    pk = world.org.get(role, (None,))[0]
    return None if role in PEOPLE or pk in {world.org.get(p, (None,))[0] for p in PEOPLE} else pk


def world_now():
    homes = {}
    org = agent_org(AGENTS_REPO, homes)
    lines = people_dropped(promise_lines(gh_file(AGENTS_REPO, PROMISES_PATH)), org, warn=True)
    board = board_ids(yaml.safe_load(gh_file(BOARD_REPO, PROJECTS_PATH))) if BOARD_REPO else {}
    return World(lines, org, board,
                 lines_at=lambda ts: people_dropped(promise_lines(file_at(AGENTS_REPO, PROMISES_PATH, ts)), org),
                 board_at=lambda ts: board_ids(yaml.safe_load(file_at(BOARD_REPO, PROJECTS_PATH, ts) or "{}")) if BOARD_REPO else {},
                 pr_state=pr_state, github_state=github_state if GITHUB_REFS else None,
                 check_state=lambda text: check_state(text, pr_state, file_text), homes=homes, ci_state=ci_state)


_POSTED = {}  # (thread, marker id, first line) -> when; the relay may lag a moment behind a post


_SERVED = {}  # role -> its wakes file (JSON text), as of the last full pass; GET /wakes/<role>.json serves it


def write_wakes(wakes):
    """Keep each owner's file where its heartbeat gate fetches it: in memory, served over HTTP in the namespace."""
    data = {f[:-5]: v for target_cos in (False, True) for f, v in wakes_data(wakes, target_cos).items()}
    if data != _SERVED:
        _SERVED.clear()
        _SERVED.update(data)
        n = sum(len(json.loads(v)["wakes"]) for v in data.values())
        log(f"wakes: serving {len(data)} owners, {n} wakes")


def send(args, pk):
    """Post, and when a post that mentions the owner is refused, post it again with no mention. The relay refuses a
    mention of a key that is not a member of the channel, and no Personal agent is in #staff (board goal
    platform/watcher-wakes, 2026-11-18). The mention wakes no one (the heartbeat gate does, from the post itself), so
    the note matters, not the mention."""
    try:
        return buzz(*args)
    except RuntimeError as e:
        if not pk:
            raise
        log(f"post with a mention refused ({str(e)[:120]}); posting it with no mention")
        if len(args) < 2 or args[-2] != "--mention":  # full_pass always puts the mention last
            raise
        return buzz(*args[:-2])


def channel_posts(ch, since):
    """Every post in ch since a time, paging back through the relay's 200 cap (at most 10 pages)."""
    out, before = [], None
    for _ in range(10):
        args = ["messages", "get", "--channel", ch, "--since", str(int(since)), "--limit", "200"]
        if before:
            args += ["--before", str(before)]
        evs = buzz(*args) or []
        out += evs
        if len(evs) < 200:
            break
        before = min(e.get("created_at", 0) for e in evs)
    return out


def full_pass(watcher_pk, dry=False):
    world = world_now()
    threads = {}
    _LINE_CHANNELS.clear()
    _LINE_CHANNELS.update(line["channel"] for line in world.lines.values())
    for t, line in world.lines.items():
        try:
            evs = buzz("messages", "thread", "--channel", line["channel"], "--event", t, "--limit", "1000")
            threads[t] = evs if isinstance(evs, list) else []
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            log(f"thread {t[:8]}: {str(e)[:200]}")
    try:
        waits, asks, world.asks = stop_read(world, time.time(), watcher_pk)
    except Exception as e:  # never stops the promise work; ask refs read as unknown until the next pass
        log(f"waits and asks not read: {type(e).__name__}: {str(e)[:200]}")
        waits, asks, world.asks = [], [], {}
    posts = plan(world, threads, watcher_pk)
    wakes = owner_wakes(world, threads, watcher_pk)
    wait_posts, wait_wakes = wait_plan(world, waits, watcher_pk)
    ask_posts, ask_wakes = ask_plan(world, asks, watcher_pk)
    posts += wait_posts + ask_posts
    merge_wakes(wakes, wait_wakes, ask_wakes, {r: list(ws) for r, ws in _FRESH_WAKES.items()})
    if dry:
        for r, w in sorted(wakes.items()):
            for x in w:
                print(f"would wake {r}: {x['kind']} {x['thread'][:8]} ({x['ref']})")
    else:
        write_wakes(wakes)
    now = time.time()
    for k in [k for k, v in _POSTED.items() if now - v > 600]:
        del _POSTED[k]
    posted = 0
    for ch, t, mid, pk, text in posts:
        key = (t, mid, text.split("\n", 1)[0])
        if key in _POSTED:
            continue
        if dry:
            print(f"would post in {t[:8]}: {text.splitlines()[0]}")
            continue
        args = ["messages", "send", "--channel", ch, "--reply-to", t, "--content", text]
        if pk:
            args += ["--mention", pk]
        try:
            send(args, pk)
            _POSTED[key] = now
            posted += 1
            log(f"posted in {t[:8]}: {text.splitlines()[0][:200]}")
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            log(f"post in {t[:8]} failed: {str(e)[:200]}")
    # Its own posts never trigger a pass (budget): the next pass reads them back into the owners' files.
    return {"promises": len(world.lines), "threads": len(threads), "posts": len(posts), "waits": len(waits),
            "asks": len(asks),
            "wakes": {r: len(w) for r, w in wakes.items() if w},
            "blocked": {t: sorted(thread_blocks(evs, t, world.lines[t]["owner"], world.org, watcher_pk)["open"])
                        for t, evs in threads.items()}}


def new_markers(since, me=""):
    """True when a post newer than since in the watched channels (CHANNELS and every channel an open line links), not
    this watcher's own, starts `blocked:`, `withdrawn:`, `promise:` or `wait:` (then a full pass is due, debounced)."""
    found = False
    for ch in CHANNELS + sorted(_LINE_CHANNELS - set(CHANNELS)):
        try:
            for e in buzz("messages", "get", "--channel", ch, "--since", str(int(since)), "--limit", "200") or []:
                if me and str(e.get("pubkey") or "").lower() == me:
                    continue
                if first_line(e).startswith(("blocked:", "withdrawn:", "promise:", "wait:")):
                    found = True
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            log(f"poll {ch[:8]}: {str(e)[:200]}")
    return found


# ---------- Freshness (the sixth job; Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops, B1 to B3) ----------
#
# An output declares how fresh it should be: in .buzz/config/freshness.yaml on pulp/hosted-agents (FRESHNESS_REPO; platform
# outputs, each naming its owner role) or in an agent's agent.yaml `outputs:` (its own outputs; the owner is the
# agent). Each has an id, a max age and one source: the last commit on a GitHub branch, or a time field in a JSON file
# on GitHub. The file's `liveness:` block adds one output per agent role with a home channel whose agent.yaml
# says `in_service: true` (cos-rh's launch check sets it once the pod first runs; a staged agent, with no pod yet,
# is not watched): `liveness-<role>`, its last heartbeat tick, read from its transcripts sidecar's tick port,
# owned by the role the block names.
#
# Every FRESHNESS_S this reads each output's age. A stale one (older than its max age, or unreadable for that long)
# gets one top level post `stale: <id> ...` in its owner's home channel (the CoS's: #staff), mentioning the owner,
# and the owner a stale wake until it posts in that thread. Once fresh again, the watcher replies `fresh: <id> ...`
# there and the thread is done (only once its age is at most half the max age, and a source unreadable for now keeps an
# open thread stale, so a borderline output does not flap). When the owner has not posted in the thread for STALE_ESCALATE_S, the watcher replies
# once `escalated: stale <id> ...` mentioning the role above it (never Brian), which gets a stale wake too. Its own
# posts are the state, as for asks; a stale thread older than STALE_WINDOW_S is not read, so a still stale output
# gets a new post then, as a reminder.

FRESHNESS_REPO = AGENTS_REPO  # RH: .buzz/config/freshness.yaml on pulp/hosted-agents
FRESHNESS_PATH = ".buzz/config/freshness.yaml"
FRESHNESS_S = int(os.environ.get("FRESHNESS_S", "1800"))
STALE_ESCALATE_S = int(os.environ.get("STALE_ESCALATE_S", str(4 * 3600)))
STALE_WINDOW_S = int(os.environ.get("STALE_WINDOW_S", str(3 * 86400)))  # a stale thread older is posted afresh
TICK_URL = os.environ.get("TICK_URL", "http://buzz-agent-{agent}-transcripts:8091/tick")  # buzz-transcripts v0.1.4 up (parity phase E)
STAFF_CHANNEL = os.environ.get("STAFF_CHANNEL", "ab32a1ee-7b21-4187-a556-de579d1c6a7a")  # RH #staff
OUTPUT_ID = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")
AGE = re.compile(r"\A([1-9][0-9]{0,4})([mh])\Z")
REPO_NAME = re.compile(r"\A[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}\Z")
REPO_PATH = re.compile(r"\A[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}){0,15}\Z")
BRANCH = re.compile(r"\A[A-Za-z0-9_-][A-Za-z0-9_./-]{0,99}\Z")
FIELD = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}(?:\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,3}\Z")
ABOUT = re.compile(r"\A[^\x00-\x1f\x7f<>`]{1,200}\Z")
STALE_POST = re.compile(r"\Astale: (?P<id>[a-z0-9][a-z0-9._-]{0,63}) ")
FRESH_POST = re.compile(r"\Afresh: (?P<id>[a-z0-9][a-z0-9._-]{0,63})(?: |\Z)")
STALE_STEP = re.compile(r"\Aescalated: stale (?P<id>[a-z0-9][a-z0-9._-]{0,63})(?: |\Z)")
_UNREAD = {}  # output id -> (since when this process could not read it, why)
UNSAFE = re.compile(r"[\x00-\x1f\x7f<>`]")  # what promise-check refuses in a ref (its TEXT)
_FRESH_WAKES = {}  # role -> [stale wake], from the last freshness pass; full_pass writes them with the rest


def max_age_s(text):
    m = AGE.match(str(text or ""))
    return int(m.group(1)) * (60 if m.group(2) == "m" else 3600) if m else None


def parse_output(d, owner, where):
    """One output from its declaration, or (None, why)."""
    if not isinstance(d, dict):
        return None, f"{where}: an output is a mapping"
    oid, age = str(d.get("id") or ""), max_age_s(d.get("max_age"))
    if not OUTPUT_ID.match(oid) or oid.startswith("liveness-"):
        return None, f"{where}: id {oid!r} is lower case letters, digits, . _ -, and never liveness-..."
    if age is None or age < 600:
        return None, f"{where}: {oid}: max_age is <n>m or <n>h, at least 10m"
    about = str(d.get("about") or oid)
    if not ABOUT.match(about):
        return None, f"{where}: {oid}: about is one line of at most 200 characters, no < > or backticks"
    srcs = [k for k in ("github_branch", "github_json") if k in d]
    if len(srcs) != 1 or not isinstance(d[srcs[0]], dict):
        return None, f"{where}: {oid}: exactly one source, github_branch or github_json"
    s = d[srcs[0]]
    repo = str(s.get("repo") or "")
    if not REPO_NAME.match(repo):
        return None, f"{where}: {oid}: repo is <org>/<repo>"
    if srcs[0] == "github_branch":
        br = str(s.get("branch") or "main")
        if not BRANCH.match(br) or ".." in br:
            return None, f"{where}: {oid}: bad branch"
        src = ("github_branch", repo, br)
    else:
        path, field, ref = str(s.get("path") or ""), str(s.get("field") or ""), str(s.get("ref") or "main")
        if not REPO_PATH.match(path) or not FIELD.match(field) or not BRANCH.match(ref) or ".." in ref:
            return None, f"{where}: {oid}: github_json takes a path, a field (a.b) and a ref"
        src = ("github_json", repo, path, field, ref)
    return {"id": oid, "owner": owner, "max_age": age, "about": about, "source": src}, None


def load_outputs(doc, agent_docs, org, homes):
    """(outputs, problems) from config/freshness.yaml's doc and {agent role: agent.yaml doc}."""
    out, problems = [], []
    doc = doc if isinstance(doc, dict) else {}
    for i, d in enumerate(doc.get("outputs") or []):
        owner = str((d or {}).get("owner") or "") if isinstance(d, dict) else ""
        if owner not in org or owner in NO_GATE:
            problems.append(f"{FRESHNESS_PATH} outputs[{i}]: owner {owner!r} is a role with a heartbeat on the org chart")
            continue
        o, why = parse_output(d, owner, f"{FRESHNESS_PATH} outputs[{i}]")
        out.append(o) if o else problems.append(why)
    for role, ad in sorted(agent_docs.items()):
        decl = ad.get("outputs") if isinstance(ad, dict) else None
        for i, d in enumerate(decl if isinstance(decl, list) else []):
            o, why = parse_output(d, role, f"agents/{role}/agent.yaml outputs[{i}]")
            out.append(o) if o else problems.append(why)
    live = doc.get("liveness")
    if isinstance(live, dict):
        owner, age = str(live.get("owner") or ""), max_age_s(live.get("max_age"))
        if owner not in org or owner in NO_GATE or age is None:
            problems.append(f"{FRESHNESS_PATH} liveness: an owner role and a max_age")
        else:
            for role in sorted(homes):
                # In service only: an agent.yaml `in_service: true` (added by cos-rh's launch check once the pod
                # first runs) means a pod exists to probe. A staged deployment has no sidecar yet, so watching it
                # from staging would page stale on Connection refused forever (experiments-rh, #staff 63afbab8,
                # 2026-12-13). A bad or missing agent.yaml has no marker and is skipped the same way.
                if not (agent_docs.get(role) or {}).get("in_service"):
                    continue
                out.append({"id": f"liveness-{role}", "owner": owner, "max_age": age,
                            "about": f"{role}'s heartbeat ticks (its sandbox's last tick, from its transcripts sidecar)",
                            "source": ("liveness", role)})
    seen, uniq = set(), []
    for o in out:
        if o["id"] in seen:
            problems.append(f"output id {o['id']} is declared twice; the first counts")
            continue
        seen.add(o["id"])
        uniq.append(o)
    return uniq, problems


def iso_ts(text):
    t = str(text or "").split(" ")[0]
    try:
        d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()


def read_time(src):
    """(unix time the output last moved, None) or (None, why it cannot be read now)."""
    try:
        if src[0] == "github_branch":
            b = gh(f"/repos/{src[1]}/branches/{urllib.parse.quote(src[2], safe='')}")
            at = iso_ts((((((b or {}).get("commit") or {}).get("commit") or {}).get("committer") or {}).get("date")))
            return (at, None) if at else (None, "no commit time on the branch")
        if src[0] == "github_json":
            d = json.loads(gh_file(src[1], src[2], src[4]))
            for k in src[3].split("."):
                d = d.get(k) if isinstance(d, dict) else None
            at = iso_ts(d)
            return (at, None) if at else (None, f"{src[3]} in {src[2]} is not a time")
        if src[0] == "liveness":
            req = urllib.request.Request(TICK_URL.format(agent=src[1]))
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=10) as r:
                d = json.loads(r.read(4096).decode())
            ticks = [iso_ts(d.get(k)) for k in ("last_tick", "last_heartbeat")]
            ticks = [t for t in ticks if t]
            return (max(ticks), None) if ticks else (None, "no tick in the sandbox's copy yet")
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except (OSError, ValueError, AttributeError) as e:
        return None, f"{type(e).__name__}: {str(e)[:120]}"
    return None, "unknown source"


def output_states(outputs, now, read=read_time):
    """{id: (stale, age or None, how)}: stale when older than its max age, or unreadable that long; else fresh, or
    None while it cannot be read for less than that (nothing to say yet)."""
    out = {}
    for o in outputs:
        at, why = read(o["source"])
        why = UNSAFE.sub("", str(why or ""))[:160] or "no reason given"  # it reaches a wake ref: no < > ` or controls
        if at is not None:
            _UNREAD.pop(o["id"], None)
            age = max(0, now - at)
            out[o["id"]] = (age > o["max_age"], age, f"last moved {fmt_age(age)} ago, max {fmt_age(o['max_age'])}")
            continue
        since = _UNREAD.setdefault(o["id"], (now, why))[0]
        _UNREAD[o["id"]] = (since, why)
        if now - since > o["max_age"]:
            out[o["id"]] = (True, None, f"unreadable for {fmt_age(now - since)} ({why}), max {fmt_age(o['max_age'])}")
        else:
            log(f"freshness {o['id']}: not read: {why}")
            out[o["id"]] = (None, None, why)
    return out


def fmt_age(s):
    s = int(s)
    return f"{s // 60} min" if s < 3 * 3600 else f"{s // 3600} h"


def owner_channel(world, role):
    return STAFF_CHANNEL if role == COS_ROLE else world.homes.get(role)


def stale_threads(world, posts_of, thread_of, watcher_pk, outputs, valid=verify_event):
    """{id: {"post", "channel", "events"}} for each output's newest open `stale:` thread (no `fresh:` reply yet), read
    from the owners' home channels: posts_of(channel) [top level posts], thread_of(channel, root) [events]."""
    want = {o["id"]: owner_channel(world, o["owner"]) for o in outputs}
    out = {}
    for ch in sorted({c for c in want.values() if c}):
        mine = [e for e in posts_of(ch) if e.get("pubkey") == watcher_pk and top_level(e) and STALE_POST.match(first_line(e))]
        for e in sorted(mine, key=lambda e: (_at(e), e.get("id", "")), reverse=True):
            oid = STALE_POST.match(first_line(e)).group("id")
            if oid in out or want.get(oid) != ch or (valid is not None and not valid(e)):
                continue
            evs = thread_of(ch, e["id"])
            if any(x.get("pubkey") == watcher_pk and FRESH_POST.match(first_line(x)) and (valid is None or valid(x))
                   for x in evs if x.get("id") != e["id"]):
                out[oid] = None  # the newest one is done: no open thread for this output
                continue
            out[oid] = {"post": e, "channel": ch, "events": evs}
    return {k: v for k, v in out.items() if v}


def freshness_plan(world, outputs, states, threads, watcher_pk, valid=verify_event):
    """(posts, wakes): posts [(channel, reply to or None, mention pubkey or None, text)], wakes {role: [wake]}."""
    posts, wakes = [], {}
    now = world.now()
    for o in outputs:
        st = states.get(o["id"])
        owner, oid = o["owner"], o["id"]
        t = threads.get(oid)
        if st is None:
            continue
        stale, age, how = st
        if t is not None and stale is None:
            # Hysteresis: with a stale thread open, a source that cannot be read for now keeps it stale (the wake and
            # the escalation clock go on), and only an age at most half the max age posts fresh: (a tick just late
            # does not flap the thread); in between, nothing changes this pass.
            stale, how = True, f"unreadable for now ({how})"
        elif t is not None and stale is False and age is not None and age > o["max_age"] / 2:
            continue
        opk = world.org.get(owner, ("",))[0] or None
        if t is None:
            ch = owner_channel(world, owner)
            if stale and ch:
                posts.append((ch, None, opk,
                              f"stale: {oid} {how}\n{owner}: {o['about']} has gone stale. Find out why, fix it or say "
                              f"what blocks it, and post in this thread. promise-watcher replies fresh: here once it moves."))
            elif stale:
                log(f"freshness {oid}: stale, but {owner} has no home channel to post in")
            continue
        root, ch = t["post"], t["channel"]
        if stale is False:
            posts.append((ch, root["id"], None, f"fresh: {oid} {how}"))
            continue
        evs = _sorted(t["events"], root["id"])
        moved = owner_moved(evs, root["id"], opk or "")
        if moved < _at(root):
            wakes.setdefault(owner, []).append({"id": root["id"], "kind": "stale", "thread": root["id"], "channel": ch,
                                                "ref": f"{oid} {how}"[:200]})
        steps = [e for e in evs if e.get("pubkey") == watcher_pk and STALE_STEP.match(first_line(e))
                 and STALE_STEP.match(first_line(e)).group("id") == oid and (valid is None or valid(e))]
        up = above(world.org, owner)
        target = up[0] if up and up[0] not in PEOPLE else None
        if target is None:
            continue
        if steps:
            tpk = world.org.get(target, ("",))[0]
            if owner_moved(evs, root["id"], tpk) < _at(steps[0]):
                wakes.setdefault(target, []).append({"id": steps[0]["id"], "kind": "stale", "thread": root["id"],
                                                     "channel": ch, "ref": f"{oid}, escalated to you from {owner}"})
        elif now - max(_at(root), moved) >= STALE_ESCALATE_S:
            tname = NAMES.get(target, target)
            posts.append((ch, root["id"], world.org.get(target, ("",))[0] or None,
                          f"escalated: stale {oid} to {tname}, with no word from {owner} for "
                          f"{fmt_age(now - max(_at(root), moved))}\n{tname}: {o['about']} is still stale ({how}); "
                          f"get it moving or say what blocks it here."))
    return posts, wakes


def with_cos_home(homes, text):
    """homes plus the CoS's own home channel when its agent.yaml names one. On the RH chart the CoS is a github
    role (it pushes the team's pull requests), so load_homes leaves it out; its liveness output and its own declared
    outputs are wanted all the same (RH parity phase E, 2026-12-02)."""
    home = agent_home(text or "")
    if home and COS_ROLE not in homes:
        homes = dict(homes)
        homes[COS_ROLE] = home
    return homes


def freshness_read():
    """(world, outputs, problems): the org, homes, agent.yaml docs and config/freshness.yaml from main."""
    homes, texts = {}, {}
    org = agent_org(AGENTS_REPO, homes, texts)
    try:
        doc = yaml.safe_load(gh_file(FRESHNESS_REPO, FRESHNESS_PATH)) or {}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        doc = {}
    if COS_ROLE not in texts:
        try:
            texts[COS_ROLE] = gh_file(AGENTS_REPO, f"{AGENT_DIR}/{COS_ROLE}/agent.yaml")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            texts[COS_ROLE] = None
    homes = with_cos_home(homes, texts.get(COS_ROLE))
    agent_docs = {}
    for role, t in texts.items():
        try:
            agent_docs[role] = yaml.safe_load(t or "") or {}
        except yaml.YAMLError:
            continue
    world = World({}, org, {}, homes=homes)
    outputs, problems = load_outputs(doc, agent_docs, org, homes)
    return world, outputs, problems


def freshness_pass(watcher_pk, dry=False):
    world, outputs, problems = freshness_read()
    for p in problems:
        log(f"freshness: {p}")
    now = time.time()
    states = output_states(outputs, now)
    pages = {}

    def posts_of(ch):
        if ch not in pages:
            pages[ch] = channel_posts(ch, now - STALE_WINDOW_S)
        return pages[ch]

    def thread_of(ch, root):
        t = buzz("messages", "thread", "--channel", ch, "--event", root, "--limit", "1000")
        return t if isinstance(t, list) else []
    threads = stale_threads(world, posts_of, thread_of, watcher_pk, outputs)
    posts, wakes = freshness_plan(world, outputs, states, threads, watcher_pk)
    changed = wakes != _FRESH_WAKES
    _FRESH_WAKES.clear()
    _FRESH_WAKES.update(wakes)
    sent = 0
    for ch, reply, pk, text in posts:
        key = (reply or ch, "freshness", " ".join(text.split("\n", 1)[0].split(" ")[:3]))
        if key in _POSTED:
            continue
        if dry:
            print(f"would post in {ch[:8]}{' thread ' + reply[:8] if reply else ''}: {text.splitlines()[0]}")
            continue
        args = ["messages", "send", "--channel", ch] + (["--reply-to", reply] if reply else []) + ["--content", text]
        if pk:
            args += ["--mention", pk]
        try:
            send(args, pk)
            _POSTED[key] = now
            sent += 1
            log(f"freshness: posted {text.splitlines()[0][:200]}")
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            log(f"freshness: post failed: {str(e)[:200]}")
    if dry:
        for r, ws in sorted(wakes.items()):
            for x in ws:
                print(f"would wake {r}: stale {x['thread'][:8]} ({x['ref']})")
    # Its own stale and fresh posts never trigger a pass (budget): the next one carries their wakes.
    return {"outputs": len(outputs), "stale": sorted(k for k, v in states.items() if v[0]), "posts": len(posts),
            "problems": len(problems)}


# ---------- The loop and the hook ----------

WAKE = threading.Event()
STATUS = {"last_pass": 0, "last": None, "hooks": 0}


class Hook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        # No /hook on RH: nothing sends webhooks, and the namespace's allow-from-same-namespace policy lets every pod
        # reach this port, so a hook would let any of them force passes. It polls instead.
        self.send_response(405)
        self.end_headers()

    def do_GET(self):
        m = re.fullmatch(r"/wakes/([a-z0-9][a-z0-9-]{0,38})\.json", self.path)
        if m:
            role = m.group(1)
            if role not in _SERVED:
                self.send_response(404)
                self.end_headers()
                return
            body = _SERVED[role].encode()
        else:
            body = json.dumps(STATUS if self.path.startswith("/state") else {"ok": True, "last_pass": STATUS["last_pass"]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def pass_due(now, last_full, pending):
    """(run a full pass now, still pending): every RECONCILE_S, or for a new marker (pending) once TRIGGER_MIN_S has
    passed since the last one; a marker inside that window waits for it (debounce), it is never dropped."""
    if now - last_full >= RECONCILE_S:
        return True, False
    if pending and now - last_full >= TRIGGER_MIN_S:
        return True, False
    return False, pending


def run():
    pk = my_pubkey()
    srv = http.server.ThreadingHTTPServer(("", PORT), Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"promise-watcher {pk[:8]} on :{PORT}, channels {','.join(c[:8] for c in CHANNELS)}")
    since, last_full, last_fresh, pending = int(time.time()) - 60, 0, 0, False
    while True:
        WAKE.wait(POLL_S)
        WAKE.clear()
        now = time.time()
        if now - last_fresh >= FRESHNESS_S:
            last_fresh = now
            try:
                STATUS["freshness"] = freshness_pass(pk)
            except Exception as e:  # never stops the promise work
                log(f"freshness pass failed: {type(e).__name__}: {str(e)[:200]}")
        pending = pending or new_markers(since - 5, pk)
        since = int(now)
        due, pending = pass_due(now, last_full, pending)
        if due:
            last_full = now  # a failed pass counts too, so a failing read is not retried every POLL_S
            try:
                STATUS["last"] = full_pass(pk)
                STATUS["last_pass"] = int(time.time())
            except Exception as e:  # keep serving; the next due pass tries again
                log(f"pass failed: {type(e).__name__}: {str(e)[:300]}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        run()
    elif cmd in ("once", "check"):
        print(json.dumps(freshness_pass(my_pubkey(), dry=cmd == "check"), indent=1))
        print(json.dumps(full_pass(my_pubkey(), dry=cmd == "check"), indent=1))
    else:
        sys.exit(__doc__)
