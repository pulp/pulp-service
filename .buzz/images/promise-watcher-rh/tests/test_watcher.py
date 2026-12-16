"""promise-watcher (Brian's promise model, 2026-11-12): refs, signatures, resolution and posting.

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import watcher as w  # noqa: E402

# The copied Personal tests use decision refs as ordinary blocks; RH runs with no board (BOARD_REPO = ""), which
# test_rh.py checks. Here the board is on, so those paths stay tested.
w.BOARD_REPO = "test/board"


def keypair(n):
    d = n
    pt = w._mul(w._G, d)
    if pt[1] % 2:
        d = w._N - d
    return d, pt[0].to_bytes(32, "big").hex()


def sign(d, ev):
    ev = dict(ev)
    ev["id"] = w.event_id(ev)
    msg, pk = bytes.fromhex(ev["id"]), bytes.fromhex(ev["pubkey"])
    aux = hashlib.sha256(b"aux" + msg).digest()
    t = (d ^ int.from_bytes(w._tagged("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    k = int.from_bytes(w._tagged("BIP0340/nonce", t + pk + msg), "big") % w._N
    r = w._mul(w._G, k)
    if r[1] % 2:
        k = w._N - k
    rb = r[0].to_bytes(32, "big")
    e = int.from_bytes(w._tagged("BIP0340/challenge", rb + pk + msg), "big") % w._N
    ev["sig"] = (rb + ((k + e * d) % w._N).to_bytes(32, "big")).hex()
    return ev


KEYS = {r: keypair(i + 11) for i, r in enumerate(["brian", "brians-claude", "cos-rh", "grocery", "todo", "watcher", "stranger"])}
PK = {r: v[1] for r, v in KEYS.items()}
ORG = w.load_org(f"""roles:
  brian: {{pubkey: {PK['brian']}, github: [bmbouter]}}
  brians-claude: {{pubkey: {PK['brians-claude']}, github: [brians-claude], reports_to: brian}}
  cos-rh: {{pubkey: {PK['cos-rh']}, github: [cos], reports_to: brians-claude}}
  grocery: {{reports_to: cos-rh}}
  todo: {{reports_to: cos-rh}}
""", {r: f'pubkey: "{PK[r]}"\n' for r in ("grocery", "todo")}.get)  # agent roles: keys from their agent.yaml
CH = "e7b736a9-0c12-422e-abe5-e18728a25331"
NOW = 1794400000


def post(role, content, reply_to=None, at=NOW - 100):
    tags = [["h", CH]] + ([["e", reply_to, "", "root"]] if reply_to else [])
    return sign(KEYS[role][0], {"pubkey": PK[role], "created_at": at, "kind": 9, "tags": tags, "content": content})


ROOTS = {r: post(r, f"{r} promises a thing", at=NOW - 9000 + i) for i, r in enumerate(["cos-rh", "grocery", "brians-claude", "brian"])}
T = {r: e["id"] for r, e in ROOTS.items()}


def line(owner):
    return {"owner": owner, "done": "x", "channel": CH, "thread": T[owner], "decision": None}


LINES = {T[r]: line(r) for r in ("cos-rh", "grocery", "brians-claude", "brian")}
BOARD = w.board_ids({"projects": [{"id": "platform", "decisions": [{"id": "loose"}],
                                   "goals": [{"id": "deliverables", "stage": "done"},
                                             {"id": "no-gm", "decisions": [{"id": "gm-certs"}]}]}]})


def world(lines=None, board=None, prs=None, old_lines=None, old_board=None, github=None):
    prs = prs or {}
    return w.World(LINES if lines is None else lines, ORG, BOARD if board is None else board,
                   lines_at=lambda ts: old_lines or {}, board_at=lambda ts: old_board or {},
                   pr_state=lambda repo, n: prs.get(f"{repo}#{n}", "missing"), github_state=github)


def plan(evs_by_owner, **kw):
    threads = {T[o]: [ROOTS[o]] + evs for o, evs in evs_by_owner.items()}
    return w.plan(world(**kw), threads, PK["watcher"])


class Refs(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(w.parse_ref("promise " + T["cos-rh"][:8]), ("promise " + T["cos-rh"][:8], "promise", T["cos-rh"][:8]))
        self.assertEqual(w.parse_ref("promise " + T["cos-rh"])[1], "promise")
        self.assertEqual(w.parse_ref("decision gm-certs")[2], "gm-certs")
        self.assertEqual(w.parse_ref("decision platform/no-gm")[2], "platform/no-gm")
        self.assertEqual(w.parse_ref("pr pulp/hosted-agents#330")[1:], ("pr", "pulp/hosted-agents#330"))
        self.assertEqual(w.parse_ref("github pulp/pulpcore#6100")[1], "github")

    def test_refused(self):
        for bad in ["waiting on Bob", "promise abc", "promise " + "a" * 12, "decision Platform", "pr cluster#3",
                    "pr pulp/hosted-agents#0", "pr pulp/hosted-agents#3 soon", "decision a/b/c", "", "promise " + T["cos-rh"][:8] + " "]:
            self.assertIsNone(w.parse_ref(bad), bad)


class Markers(unittest.TestCase):
    def blocks(self, owner, evs, valid=w.verify_event):
        return w.thread_blocks([ROOTS[owner]] + evs, T[owner], owner, ORG, PK["watcher"], valid)

    def test_owner_and_above_block(self):
        for who in ("grocery", "cos-rh", "brians-claude", "brian"):
            st = self.blocks("grocery", [post(who, "blocked: decision gm-certs\nwaiting on the cert call", T["grocery"])])
            self.assertEqual(list(st["open"]), ["decision gm-certs"], who)

    def test_peer_and_stranger_ignored(self):
        for who in ("todo", "stranger", "watcher"):
            st = self.blocks("grocery", [post(who, "blocked: decision gm-certs", T["grocery"])])
            self.assertEqual(st["open"], {}, who)
            if who != "watcher":
                self.assertIn("only grocery or a role above it", st["rejected"][0][1])

    def test_forged_signature_ignored(self):
        e = dict(post("cos-rh", "blocked: decision gm-certs", T["cos-rh"]), sig="0" * 128)
        st = self.blocks("cos-rh", [e])
        self.assertEqual(st["open"], {})
        self.assertIn("signature", st["rejected"][0][1])
        # the board and the tick pass valid=None and trust the relay
        self.assertEqual(list(self.blocks("cos-rh", [e], valid=None)["open"]), ["decision gm-certs"])

    def test_tampered_content_ignored(self):
        e = dict(post("cos-rh", "hello", T["cos-rh"]), content="blocked: decision gm-certs")
        self.assertEqual(self.blocks("cos-rh", [e])["open"], {})

    def test_free_text_refused(self):
        st = self.blocks("cos-rh", [post("cos-rh", "blocked: waiting on Bob to answer", T["cos-rh"])])
        self.assertEqual(st["open"], {})
        self.assertIn("free text is refused", st["rejected"][0][1])

    def test_not_first_line(self):
        st = self.blocks("cos-rh", [post("cos-rh", "Status.\nblocked: decision gm-certs", T["cos-rh"])])
        self.assertEqual((st["open"], st["rejected"]), ({}, []))

    def test_unblocked_by_watcher_only(self):
        evs = [post("cos-rh", "blocked: pr pulp/hosted-agents#9", T["cos-rh"], at=NOW - 50),
               post("cos-rh", "unblocked: pr pulp/hosted-agents#9 merged", T["cos-rh"], at=NOW - 40)]
        self.assertEqual(list(self.blocks("cos-rh", evs)["open"]), ["pr pulp/hosted-agents#9"])
        evs[1] = post("watcher", "unblocked: pr pulp/hosted-agents#9 merged", T["cos-rh"], at=NOW - 40)
        st = self.blocks("cos-rh", evs)
        self.assertEqual(st["open"], {})
        self.assertEqual(st["last_unblock"], NOW - 40)

    def test_ignored_reply_drops_the_marker(self):
        m = post("cos-rh", "blocked: decision nope", T["cos-rh"], at=NOW - 50)
        st = self.blocks("cos-rh", [m, post("watcher", f"ignored: {m['id'][:8]} no decision", T["cos-rh"], at=NOW - 40)])
        self.assertEqual((st["open"], st["rejected"]), ({}, []))

    def test_last_owner(self):
        st = self.blocks("cos-rh", [post("cos-rh", "working", T["cos-rh"], at=NOW - 70), post("brian", "ok", T["cos-rh"], at=NOW - 10)])
        self.assertEqual(st["last_owner"], NOW - 70)


class Resolution(unittest.TestCase):
    def r(self, kind, value, waiting=None, **kw):
        return w.resolve(world(**kw), kind, value, waiting or T["cos-rh"], NOW - 50)

    def test_promise(self):
        self.assertEqual(self.r("promise", T["grocery"][:8]), ("open", None))
        self.assertEqual(self.r("promise", T["grocery"]), ("open", None))
        gone = {t: l for t, l in LINES.items() if t != T["grocery"]}
        self.assertEqual(self.r("promise", T["grocery"][:8], lines=gone, old_lines=LINES)[0], "resolved")
        self.assertEqual(self.r("promise", T["grocery"][:8], lines=gone)[0], "invalid")
        self.assertIn("cannot wait on itself", self.r("promise", T["cos-rh"][:8])[1])

    def test_brian_is_asked_by_decision_only(self):
        st, why = self.r("promise", T["brian"][:8])
        self.assertEqual(st, "invalid")
        self.assertIn("never a promise of theirs", why)

    def test_decision(self):
        self.assertEqual(self.r("decision", "gm-certs"), ("open", None))
        self.assertEqual(self.r("decision", "loose"), ("open", None))
        self.assertEqual(self.r("decision", "platform/no-gm"), ("open", None))
        self.assertEqual(self.r("decision", "platform/deliverables")[0], "resolved")
        self.assertEqual(self.r("decision", "gm-certs", board={}, old_board=BOARD)[0], "resolved")
        self.assertEqual(self.r("decision", "made-up")[0], "invalid")

    def test_pr(self):
        prs = {"pulp/hosted-agents#9": "open", "pulp/hosted-agents#10": "merged", "pulp/hosted-agents#11": "closed"}
        self.assertEqual(self.r("pr", "pulp/hosted-agents#9", prs=prs), ("open", None))
        self.assertEqual(self.r("pr", "pulp/hosted-agents#10", prs=prs), ("resolved", "merged"))
        self.assertEqual(self.r("pr", "pulp/hosted-agents#11", prs=prs), ("resolved", "closed without merging"))
        self.assertEqual(self.r("pr", "pulp/hosted-agents#12", prs=prs)[0], "invalid")
        self.assertEqual(w.resolve(w.World(LINES, ORG, BOARD, pr_state=lambda r, n: None), "pr", "a/b#1", T["cos-rh"], 0)[0],
                         "unknown")

    def test_github(self):
        self.assertIn("not enabled", self.r("github", "pulp/pulpcore#1")[1])
        self.assertEqual(self.r("github", "pulp/pulpcore#1", github=lambda r, n: "merged"), ("resolved", "merged"))


def ts(at):
    import datetime as _d
    return _d.datetime.fromtimestamp(at, _d.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


class Until(unittest.TestCase):
    """The time wait (Brian's Claude, #staff 6f84bc4d e69d918b, 2026-11-24)."""

    def test_parse(self):
        self.assertEqual(w.parse_ref("until 2026-11-25T13:30Z Builder's first daily line"),
                         ("until 2026-11-25T13:30Z", "until", "2026-11-25T13:30Z"))
        for bad in ["until 2026-11-25T13:30Z", "until 2026-11-25T13:30Z ", "until 2026-11-25 13:30Z why",
                    "until 2026-11-25T13:30 why", "until tomorrow why", "until 2026-11-25T13:30:00Z why"]:
            self.assertIsNone(w.parse_ref(bad), bad)

    def test_marker_key_drops_the_reason(self):
        st = w.thread_blocks([ROOTS["cos-rh"], post("cos-rh", f"blocked: until {ts(NOW + 3600)} the daily line", T["cos-rh"])],
                             T["cos-rh"], "cos-rh", ORG, PK["watcher"])
        self.assertEqual(list(st["open"]), [f"until {ts(NOW + 3600)}"])

    def test_no_reason_refused(self):
        st = w.thread_blocks([ROOTS["cos-rh"], post("cos-rh", f"blocked: until {ts(NOW + 3600)}", T["cos-rh"])],
                             T["cos-rh"], "cos-rh", ORG, PK["watcher"])
        self.assertEqual(st["open"], {})
        self.assertIn("until <YYYY-MM-DDTHH:MMZ> <reason>", st["rejected"][0][1])

    def r(self, value, now, marker_at=NOW):
        return w.resolve(w.World(LINES, ORG, BOARD, now=lambda: now), "until", value, T["cos-rh"], marker_at)

    def test_resolve(self):
        at = NOW + 3600 - (NOW + 3600) % 60
        self.assertEqual(self.r(ts(at), at - 1), ("open", None))
        self.assertEqual(self.r(ts(at), at), ("resolved", "time passed"))
        self.assertEqual(self.r(ts(NOW - 60), NOW)[0], "invalid")
        self.assertIn("at most 7 days", self.r(ts(NOW + 8 * 86400), NOW)[1])
        self.assertEqual(self.r(ts(NOW + 7 * 86400 - 60), NOW)[0], "open")
        self.assertIn("not a time", self.r("2026-13-40T25:99Z", NOW)[1])

    def test_posts_unblocked_when_due(self):
        at = NOW + 3600 - (NOW + 3600) % 60
        m = post("grocery", f"blocked: until {ts(at)} waiting for the morning run", T["grocery"])
        threads = {T["grocery"]: [ROOTS["grocery"], m]}
        self.assertEqual(w.plan(w.World(LINES, ORG, BOARD, now=lambda: at - 60), threads, PK["watcher"]), [])
        out = w.plan(w.World(LINES, ORG, BOARD, now=lambda: at + 60), threads, PK["watcher"])
        self.assertEqual([(o[2], o[3], o[4].split("\n")[0]) for o in out],
                         [(m["id"], PK["grocery"], f"unblocked: until {ts(at)} time passed")])
        u = post("watcher", out[0][4], T["grocery"], at=at + 60)
        self.assertEqual(w.thread_blocks(threads[T["grocery"]] + [u], T["grocery"], "grocery", ORG, PK["watcher"])["open"], {})

    def test_too_far_is_ignored(self):
        m = post("cos-rh", f"blocked: until {ts(NOW + 30 * 86400)} later", T["cos-rh"])
        out = w.plan(w.World(LINES, ORG, BOARD, now=lambda: NOW), {T["cos-rh"]: [ROOTS["cos-rh"], m]}, PK["watcher"])
        self.assertTrue(out[0][4].startswith(f"ignored: {m['id'][:8]} an until block waits at most"))


class Withdrawn(unittest.TestCase):
    """A wrong block withdrawn by the owner or above (Brian's Claude, #staff 4dbdac54 def36741, 2026-11-25)."""

    def blocks(self, *evs, owner="grocery"):
        return w.thread_blocks([ROOTS[owner]] + list(evs), T[owner], owner, ORG, PK["watcher"], w.verify_event)

    def test_owner_withdraws_an_open_decision(self):
        b = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 90)
        u = post("grocery", f"blocked: until {ts(NOW + 3600)} the morning run", T["grocery"], at=NOW - 80)
        x = post("grocery", "withdrawn: decision loose it waits on the time, not the decision", T["grocery"], at=NOW - 70)
        st = self.blocks(b, u, x)
        self.assertEqual(list(st["open"]), [f"until {ts(NOW + 3600)}"])
        self.assertEqual(st["rejected"], [])
        # The decision is still open, so a pass posts nothing: no unblocked:, no ignored:.
        self.assertEqual(plan({"grocery": [b, x]}), [])

    def test_role_above_withdraws(self):
        b = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 90)
        x = post("cos-rh", "withdrawn: decision loose", T["grocery"], at=NOW - 70)
        self.assertEqual(self.blocks(b, x)["open"], {})

    def test_until_ref_without_reason(self):
        b = post("grocery", f"blocked: until {ts(NOW + 3600)} the morning run", T["grocery"], at=NOW - 90)
        x = post("grocery", f"withdrawn: until {ts(NOW + 3600)}", T["grocery"], at=NOW - 70)
        self.assertEqual(self.blocks(b, x)["open"], {})

    def test_a_later_block_counts_again(self):
        b = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 90)
        x = post("grocery", "withdrawn: decision loose", T["grocery"], at=NOW - 80)
        b2 = post("grocery", "blocked: decision loose again", T["grocery"], at=NOW - 70)
        b3 = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 60)
        st = self.blocks(b, x, b2, b3)
        self.assertEqual(list(st["open"]), ["decision loose"])
        self.assertEqual([e["id"] for e, _ in st["rejected"]], [b2["id"]])

    def test_refused(self):
        b = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 90)
        cases = [(post("todo", "withdrawn: decision loose", T["grocery"], at=NOW - 80), "only grocery or a role above"),
                 (post("grocery", "withdrawn: pr pulp/hosted-agents#1", T["grocery"], at=NOW - 79), "no open block `pr pulp/hosted-agents#1`"),
                 (post("grocery", "withdrawn: the old one", T["grocery"], at=NOW - 78), "a withdrawal is exactly")]
        for x, why in cases:
            st = self.blocks(b, x)
            self.assertEqual(list(st["open"]), ["decision loose"], why)
            self.assertIn(why, st["rejected"][0][1])
        out = plan({"grocery": [b, cases[0][0]]})
        self.assertEqual([o[4].split(" ", 2)[:2] for o in out], [["ignored:", cases[0][0]["id"][:8]]])
        # Once answered with ignored:, it is not refused again.
        i = post("watcher", out[0][4], T["grocery"], at=NOW - 50)
        self.assertEqual(self.blocks(b, cases[0][0], i)["rejected"], [])

    def test_bad_signature(self):
        b = post("grocery", "blocked: decision loose", T["grocery"], at=NOW - 90)
        x = dict(post("grocery", "withdrawn: decision loose", T["grocery"], at=NOW - 80), sig="00" * 64)
        st = self.blocks(b, x)
        self.assertEqual(list(st["open"]), ["decision loose"])
        self.assertIn("signature", st["rejected"][0][1])


class Posting(unittest.TestCase):
    def test_unblocked_mentions_the_owner(self):
        m = post("grocery", "blocked: pr pulp/hosted-agents#10", T["grocery"])
        out = plan({"grocery": [m]}, prs={"pulp/hosted-agents#10": "merged"})
        self.assertEqual(len(out), 1)
        ch, t, mid, pk, text = out[0]
        self.assertEqual((ch, t, mid, pk), (CH, T["grocery"], m["id"], PK["grocery"]))
        self.assertEqual(text.split("\n")[0], "unblocked: pr pulp/hosted-agents#10 merged")

    def test_still_open_posts_nothing(self):
        self.assertEqual(plan({"grocery": [post("grocery", "blocked: pr pulp/hosted-agents#9", T["grocery"])]},
                              prs={"pulp/hosted-agents#9": "open"}), [])

    def test_already_unblocked_posts_nothing(self):
        evs = [post("grocery", "blocked: pr pulp/hosted-agents#10", T["grocery"], at=NOW - 50),
               post("watcher", "unblocked: pr pulp/hosted-agents#10 merged", T["grocery"], at=NOW - 40)]
        self.assertEqual(plan({"grocery": evs}, prs={"pulp/hosted-agents#10": "merged"}), [])

    def test_reblocked_after_unblock_unblocks_again(self):
        evs = [post("grocery", "blocked: pr pulp/hosted-agents#10", T["grocery"], at=NOW - 50),
               post("watcher", "unblocked: pr pulp/hosted-agents#10 merged", T["grocery"], at=NOW - 40),
               post("grocery", "blocked: pr pulp/hosted-agents#10", T["grocery"], at=NOW - 30)]
        self.assertEqual(len(plan({"grocery": evs}, prs={"pulp/hosted-agents#10": "merged"})), 1)

    def test_refusals_are_said_once(self):
        m = post("todo", "blocked: decision gm-certs", T["grocery"])
        out = plan({"grocery": [m]})
        self.assertEqual(out[0][4].split(" ")[:2], ["ignored:", m["id"][:8]])
        self.assertIsNone(out[0][3])
        said = post("watcher", out[0][4], T["grocery"], at=NOW - 10)
        self.assertEqual(plan({"grocery": [m, said]}), [])

    def test_missing_ref_is_ignored_with_reason(self):
        out = plan({"cos-rh": [post("cos-rh", "blocked: decision made-up", T["cos-rh"])]})
        self.assertIn("no decision or goal made-up", out[0][4])

    def test_cycle_refused(self):
        a = post("cos-rh", f"blocked: promise {T['grocery'][:8]}", T["cos-rh"])
        b = post("grocery", f"blocked: promise {T['cos-rh'][:8]}", T["grocery"])
        out = plan({"cos-rh": [a], "grocery": [b]})
        self.assertEqual(len(out), 2)
        self.assertTrue(all("wait on itself" in o[4] for o in out))

    def test_chain_through_promise_unblocks_when_closed(self):
        a = post("cos-rh", f"blocked: promise {T['grocery'][:8]}", T["cos-rh"])
        gone = {t: l for t, l in LINES.items() if t != T["grocery"]}
        out = w.plan(world(lines=gone, old_lines=LINES), {T["cos-rh"]: [ROOTS["cos-rh"], a]}, PK["watcher"])
        self.assertTrue(out[0][4].startswith(f"unblocked: promise {T['grocery'][:8]} closed"))

    def test_full_pass_posts_with_mention(self):
        m = post("grocery", "blocked: pr pulp/hosted-agents#10", T["grocery"])
        sent = []

        def fake_buzz(*args):
            if args[:2] == ("messages", "thread"):
                t = args[args.index("--event") + 1]
                return [ROOTS["grocery"], m] if t == T["grocery"] else [r for r in ROOTS.values() if r["id"] == t]
            if args[:2] == ("messages", "get"):  # the waits and asks read (no silent stops)
                return []
            sent.append(args)
            return {"accepted": True}
        saved = (w.buzz, w.world_now, w.CHANNELS)
        try:
            w.buzz, w.world_now, w.CHANNELS = fake_buzz, lambda: world(prs={"pulp/hosted-agents#10": "merged"}), [CH]
            w._POSTED.clear()
            w.full_pass(PK["watcher"])
            w.full_pass(PK["watcher"])  # the relay has not caught up: no second post
        finally:
            w.buzz, w.world_now, w.CHANNELS = saved
        self.assertEqual(len(sent), 1)
        a = sent[0]
        self.assertEqual(a[a.index("--reply-to") + 1], T["grocery"])
        self.assertEqual(a[a.index("--mention") + 1], PK["grocery"])
        self.assertTrue(a[a.index("--content") + 1].startswith("unblocked: pr pulp/hosted-agents#10 merged"))

    def test_home_channel_lines_are_read_and_polled(self):
        """Board goal platform/agent-promise-threads (2026-11-19): a Personal agent's promise lives in its home
        channel, which is not in CHANNELS. The pass reads that thread and answers there, and the poll for new
        blocked: posts covers every channel an open line links."""
        home = "7a52653e-b195-5848-a44b-05df3e2f22af"
        root = sign(KEYS["grocery"][0], {"pubkey": PK["grocery"], "created_at": NOW - 9000, "kind": 9,
                                         "tags": [["h", home]], "content": "grocery promises a thing at home"})
        m = sign(KEYS["grocery"][0], {"pubkey": PK["grocery"], "created_at": NOW - 100, "kind": 9,
                                      "tags": [["h", home], ["e", root["id"], "", "root"]],
                                      "content": "blocked: pr pulp/hosted-agents#10"})
        lines = {root["id"]: {"owner": "grocery", "done": "x", "channel": home, "thread": root["id"], "decision": None}}
        sent, polled = [], []

        def fake_buzz(*args):
            if args[:2] == ("messages", "thread"):
                self.assertEqual(args[args.index("--channel") + 1], home)
                return [root, m]
            if args[:2] == ("messages", "get"):
                polled.append(args[args.index("--channel") + 1])
                return []
            sent.append(args)
            return {"accepted": True}
        saved = (w.buzz, w.world_now, w.CHANNELS, set(w._LINE_CHANNELS))
        try:
            w.buzz, w.world_now, w.CHANNELS = fake_buzz, lambda: world(lines=lines, prs={"pulp/hosted-agents#10": "merged"}), [CH]
            w._POSTED.clear()
            w._LINE_CHANNELS.clear()
            w.full_pass(PK["watcher"])
            w.new_markers(NOW)
        finally:
            w.buzz, w.world_now, w.CHANNELS = saved[:3]
            w._LINE_CHANNELS.clear()
            w._LINE_CHANNELS.update(saved[3])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][sent[0].index("--channel") + 1], home)
        self.assertTrue(sent[0][sent[0].index("--content") + 1].startswith("unblocked: pr pulp/hosted-agents#10 merged"))
        self.assertEqual(sorted(set(polled)), sorted([CH, home]))  # the pass's waits and asks read reads CH too


class Lines(unittest.TestCase):
    def test_both_shapes(self):
        t = T["cos-rh"]
        text = (f"# Promises\n- owner: a role in config/org-chart.yaml\n"
                f"- owner: cos-rh | done when: a thing | link: {CH}/{t}\n"
                f"- owner: grocery | done when: b | by: 2026-11-14 16:15 UTC | link: {CH}/{T['grocery']} decision platform/no-gm\n")
        got = w.promise_lines(text)
        self.assertEqual(sorted(l["owner"] for l in got.values()), ["cos-rh", "grocery"])
        self.assertEqual(got[T["grocery"]]["decision"], "platform/no-gm")



class Targets(unittest.TestCase):
    def test_goal_and_decision_targets(self):
        """2026-11-16: a link may name `goal <project>/<goal>`; such a line is still a promise the watcher reads."""
        ch, t = "e7b736a9-0c12-422e-abe5-e18728a25331", "a" * 64
        base = f"- owner: cos | done when: x | link: {ch}/{t}"
        for extra in ("", " decision gm-certs", " goal platform/deliverables"):
            self.assertIn(t, w.promise_lines(base + extra + "\n"), extra)
        self.assertEqual(w.promise_lines(base + " goal platform/x\n")[t]["goal"], "platform/x")


class Checks(unittest.TestCase):
    """bc-verify (2026-11-16): a line's check, tested by code; when it holds the watcher posts a bare `verified`."""
    CHECK = "pr pulp/hosted-agents#537 merged"

    def lines(self, check=CHECK):
        out = dict(LINES)
        out[T["grocery"]] = dict(line("grocery"), check=check)
        return out

    def plan(self, evs, states, check=CHECK):
        wd = world(lines=self.lines(check))
        wd.check_state = lambda text: states.get(text, (None, "unread"))
        return w.plan(wd, {T["grocery"]: [ROOTS["grocery"]] + evs}, PK["watcher"])

    def test_line_with_check(self):
        t = T["grocery"]
        text = f"- owner: grocery | done when: x | link: {CH}/{t} goal platform/bc-dependence | check: {self.CHECK}\n"
        got = w.promise_lines(text)[t]
        self.assertEqual((got["goal"], got["check"]), ("platform/bc-dependence", self.CHECK))
        self.assertIsNone(w.promise_lines(f"- owner: grocery | done when: x | link: {CH}/{t}\n")[t]["check"])

    def test_parse(self):
        self.assertEqual(w.parse_check(self.CHECK), ("pr", "pulp/hosted-agents", "537"))
        self.assertEqual(w.parse_check("file pulp/hosted-agents staff/a.md contains a line here"),
                         ("file", "pulp/hosted-agents", "staff/a.md", "contains", "a line here"))
        for bad in ("pr pulp/x#5 merged", "file pulp/hosted-agents ../x contains y", "sandbox builder ready", "pr pulp/hosted-agents#5"):
            self.assertIsNone(w.parse_check(bad), bad)

    def test_holds(self):
        prs = {"pulp/hosted-agents#537": "merged", "pulp/hosted-agents#5": "open"}
        files = {("pulp/hosted-agents", "a.md"): "x\n  token: from SOPS\n", ("pulp/hosted-agents", "gone.md"): w.FILE_MISSING}
        st = lambda text: w.check_state(text, lambda r, n: prs.get(f"{r}#{n}"), lambda r, p: files.get((r, p)))
        self.assertEqual(st(self.CHECK)[0], True)
        self.assertEqual(st("pr pulp/hosted-agents#5 merged")[0], False)
        self.assertEqual(st("pr pulp/hosted-agents#6 merged")[0], None)
        self.assertEqual(st("file pulp/hosted-agents a.md contains token: from SOPS")[0], True)
        self.assertEqual(st("file pulp/hosted-agents a.md lacks token: from SOPS")[0], False)
        self.assertEqual(st("file pulp/hosted-agents gone.md lacks token")[0], True)
        self.assertEqual(st("file pulp/hosted-agents gone.md contains token")[0], False)
        self.assertEqual(st("file pulp/hosted-agents dark.md lacks token")[0], None)

    def test_holding_check_posts_bare_verified_mentioning_the_owner(self):
        posts = self.plan([], {self.CHECK: (True, "merged")})
        self.assertEqual([(p[3], p[4]) for p in posts][0], (PK["grocery"], "verified"))
        self.assertTrue(posts[1][4].startswith(f"checked: {self.CHECK} holds (merged)"), posts[1][4])
        # The note asks the owner to open the removal PR, so it mentions the owner too (watcher-wakes-how).
        self.assertEqual(posts[1][3], PK["grocery"])

    def test_open_or_unread_check_posts_nothing(self):
        self.assertEqual(self.plan([], {self.CHECK: (False, "open")}), [])
        self.assertEqual(self.plan([], {}), [])

    def test_once(self):
        v = post("watcher", "verified", T["grocery"])
        self.assertEqual(self.plan([v], {self.CHECK: (True, "merged")}), [])

    def test_someone_elses_verified_does_not_stop_it(self):
        v = post("stranger", "verified", T["grocery"])
        self.assertEqual(len(self.plan([v], {self.CHECK: (True, "merged")})), 2)

    def test_no_check_no_verified(self):
        wd = world()
        wd.check_state = lambda text: (True, "merged")
        self.assertEqual(w.plan(wd, {T["grocery"]: [ROOTS["grocery"]]}, PK["watcher"]), [])


if __name__ == "__main__":
    unittest.main()
