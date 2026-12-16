"""cos-tick: stall escalation up the RH org chart by code, never to a person.

Run: python3 -m unittest discover -s .buzz/images/buzz-agent-cos-rh/tests
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("cos_tick", os.path.join(HERE, "..", "bin", "cos-tick"))
_spec = importlib.util.spec_from_loader("cos_tick", _loader)
t = importlib.util.module_from_spec(_spec)
_loader.exec_module(t)
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))

H = 3600
NOW = 1_800_000_000


def keypair(n):
    d = n
    pt = t._mul(t._G, d)
    if pt[1] % 2:
        d = t._N - d
    return d, pt[0].to_bytes(32, "big").hex()


def sign(d, ev):
    ev = dict(ev)
    ev["id"] = t.event_id(ev)
    msg, pk = bytes.fromhex(ev["id"]), bytes.fromhex(ev["pubkey"])
    aux = hashlib.sha256(b"aux" + msg).digest()
    tt = (d ^ int.from_bytes(t._tagged("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    k = int.from_bytes(t._tagged("BIP0340/nonce", tt + pk + msg), "big") % t._N
    r = t._mul(t._G, k)
    if r[1] % 2:
        k = t._N - k
    rb = r[0].to_bytes(32, "big")
    e = int.from_bytes(t._tagged("BIP0340/challenge", rb + pk + msg), "big") % t._N
    ev["sig"] = (rb + ((k + e * d) % t._N).to_bytes(32, "big")).hex()
    return ev


KEYS = {r: keypair(i + 21) for i, r in enumerate(["brian", "dkliban", "ddebrito", "brians-claude", "cos-rh", "pulpbot",
                                                    "watcher", "stranger"])}
PKS = {r: v[1] for r, v in KEYS.items()}
COS, BC, PB, WATCH = PKS["cos-rh"], PKS["brians-claude"], PKS["pulpbot"], PKS["watcher"]
CHART = f"""roles:
  brian: {{pubkey: {PKS['brian']}, github: [bmbouter]}}
  dkliban: {{pubkey: {PKS['dkliban']}, github: [dkliban]}}
  ddebrito: {{pubkey: {PKS['ddebrito']}, github: [decko]}}
  brians-claude: {{pubkey: {BC}, reports_to: [brian, dkliban, ddebrito]}}
  cos-rh: {{pubkey: {COS}, github: [hosted-pulp-bot], reports_to: brians-claude}}
  pulpbot: {{reports_to: cos-rh}}
"""
STAFF = "ab32a1ee-7b21-4187-a556-de579d1c6a7a"
BENCH = "b161c068-e2bb-4639-9b2b-e55f53cb8c81"
PEOPLE_KEYS = {PKS["brian"], PKS["dkliban"], PKS["ddebrito"]}
ROLE_OF = {v: r for r, v in PKS.items()}


def ev(eid, pk, at, content):
    """A signed event from pk's role; eid names a thread root to make (its real id is the signed one)."""
    return sign(KEYS[ROLE_OF[pk]][0], {"pubkey": pk, "created_at": at, "kind": 9, "content": content, "tags": []})


def forged(pk, at, content):
    e = ev(None, PKS["stranger"], at, content)
    return dict(e, pubkey=pk)


class Fake:
    def __init__(self, threads, promises):
        self.threads, self.promises, self.sent = threads, promises, []

    def read(self, path):
        if path == ".buzz/config/org-chart.yaml":
            return CHART
        if path == ".buzz/staff/promises.md":
            return self.promises
        if path == ".buzz/agents/pulpbot/agent.yaml":
            return f"pubkey: {PB}\n"
        raise t.urllib.error.HTTPError(path, 404, "no", {}, None)

    def call(self, *args):
        if args[:2] == ("messages", "thread"):
            return self.threads[args[args.index("--event") + 1]]
        if args[:2] == ("messages", "send"):
            self.sent.append(args)
            return {"accepted": True}
        raise AssertionError(args)


def promises(*lines):
    return "# Promise list\n\n" + "".join(lines)


def root(pk, at):
    return ev(None, pk, at, "promise")


def pb_line(r):
    return f"- owner: pulpbot | done when: the bench passes | link: {BENCH}/{r['id']}\n"


def cos_line(r):
    return f"- owner: cos-rh | done when: PulpBot is benched | link: {STAFF}/{r['id']}\n"


class Tick(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        t.STATE = os.path.join(self.dir.name, "state.json")
        t.WATCHER = WATCH

    def tearDown(self):
        self.dir.cleanup()

    def tick(self, fake, now, capsys=None):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            t.run(now=now, read_file=fake.read, call=fake.call)
        return buf.getvalue()

    def thread(self, owner_pk, at, *more):
        r = root(owner_pk, at)
        return r, [r, *more]

    def sent_content(self, fake):
        return fake.sent[-1][fake.sent[-1].index("--content") + 1]

    def test_a_quiet_agent_promise_is_cos_rhs_first_then_brians_claude_a_day_later(self):
        r, th = self.thread(PB, NOW - 5 * H)
        fake = Fake({r["id"]: th}, promises(pb_line(r)))
        out = self.tick(fake, NOW)
        self.assertEqual(len(fake.sent), 1)
        self.assertNotIn("--mention", fake.sent[0])  # cos-rh is the tick's own key: a brief line, not a mention
        self.assertIn(f"Stalled promise: pulpbot's {r['id'][:8]}", out)
        self.assertTrue(self.sent_content(fake).startswith(f"stalled: pulpbot {r['id'][:8]} "))
        th.append(ev(None, COS, NOW, self.sent_content(fake)))
        fake.sent.clear()
        self.tick(fake, NOW + 2 * H)
        self.assertEqual(fake.sent, [])  # once per step
        self.tick(fake, NOW + 25 * H)
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(fake.sent[0][fake.sent[0].index("--mention") + 1], BC)
        th.append(ev(None, COS, NOW + 25 * H, self.sent_content(fake)))
        fake.sent.clear()
        self.tick(fake, NOW + 80 * H)
        self.assertEqual(fake.sent, [])  # the chain stops at Brian's Claude: never a person

    def test_a_forged_stalled_reply_is_not_a_step(self):
        r, th = self.thread(PB, NOW - 5 * H)
        th.append(forged(COS, NOW - H, f"stalled: pulpbot {r['id'][:8]} forged"))
        fake = Fake({r["id"]: th}, promises(pb_line(r)))
        self.tick(fake, NOW)
        self.assertEqual(len(fake.sent), 1)
        self.assertNotIn("--mention", fake.sent[0])  # still step one, to cos-rh

    def test_cos_rhs_own_quiet_promise_goes_to_brians_claude(self):
        r, th = self.thread(COS, NOW - 5 * H)
        fake = Fake({r["id"]: th}, promises(cos_line(r)))
        out = self.tick(fake, NOW)
        self.assertEqual(fake.sent[0][fake.sent[0].index("--mention") + 1], BC)
        self.assertIn(f"Stalled promise: your {r['id'][:8]}", out)

    def test_no_mention_ever_names_a_person(self):
        r1, th1 = self.thread(PB, NOW - 50 * H)
        r2, th2 = self.thread(COS, NOW - 50 * H)
        fake = Fake({r1["id"]: th1, r2["id"]: th2}, promises(pb_line(r1), cos_line(r2)))
        for h in range(0, 200, 6):
            self.tick(fake, NOW + h * H)
            for a in fake.sent:
                if "--mention" in a:
                    self.assertNotIn(a[a.index("--mention") + 1], PEOPLE_KEYS)
                fake.threads[a[a.index("--reply-to") + 1]].append(ev(None, COS, NOW + h * H, a[a.index("--content") + 1]))
            fake.sent.clear()

    def test_the_owner_posting_or_a_block_or_verified_holds_it(self):
        for pk, text in ((PB, "working on it"), (PB, "blocked: pr pulp/hosted-agents#5"), (COS, "verified"),
                         (PB, "blocked: until 2027-02-01T00:00Z release")):
            r, th = self.thread(PB, NOW - 9 * H, ev(None, pk, NOW - 1 * H, text))
            fake = Fake({r["id"]: th}, promises(pb_line(r)))
            self.tick(fake, NOW)
            self.assertEqual(fake.sent, [], text)

    def test_forged_posts_hold_nothing(self):
        for pk, text in ((PB, "working on it"), (PB, "blocked: pr pulp/hosted-agents#5"), (COS, "verified")):
            r, th = self.thread(PB, NOW - 9 * H, forged(pk, NOW - 1 * H, text))
            fake = Fake({r["id"]: th}, promises(pb_line(r)))
            self.tick(fake, NOW)
            self.assertEqual(len(fake.sent), 1, text)

    def test_the_watchers_unblock_ends_a_block_and_counts_as_movement(self):
        r, th = self.thread(PB, NOW - 30 * H, ev(None, PB, NOW - 29 * H, "blocked: pr pulp/hosted-agents#5"),
                            ev(None, WATCH, NOW - 2 * H, "unblocked: pr pulp/hosted-agents#5 merged"))
        fake = Fake({r["id"]: th}, promises(pb_line(r)))
        self.tick(fake, NOW)
        self.assertEqual(fake.sent, [])
        self.tick(fake, NOW + 3 * H)
        self.assertEqual(len(fake.sent), 1)

    def test_an_unblock_from_another_key_or_forged_does_not_count(self):
        for unblock in (ev(None, PKS["stranger"], NOW - 20 * H, "unblocked: pr pulp/hosted-agents#5 merged"),
                        forged(WATCH, NOW - 20 * H, "unblocked: pr pulp/hosted-agents#5 merged")):
            r, th = self.thread(PB, NOW - 30 * H, ev(None, PB, NOW - 29 * H, "blocked: pr pulp/hosted-agents#5"), unblock)
            fake = Fake({r["id"]: th}, promises(pb_line(r)))
            self.tick(fake, NOW)
            self.assertEqual(fake.sent, [])

    def test_a_busy_thread_checks_each_event_once(self):
        r = root(PB, NOW - 40 * H)
        th = [r, ev(None, PB, NOW - 39 * H, "blocked: pr pulp/hosted-agents#5"),
              ev(None, WATCH, NOW - 30 * H, "unblocked: pr pulp/hosted-agents#5 merged")]
        th += [ev(None, PB, NOW - 29 * H + i, f"note {i}") for i in range(40)]
        th += [ev(None, COS, NOW - 20 * H + i, f"note {i}") for i in range(20)]
        th.append(ev(None, COS, NOW - 2 * H, f"stalled: pulpbot {r['id'][:8]} step"))
        calls = []

        def counting(e):
            calls.append(e["id"])
            return t.verify_event(e)
        org = t.load_org(CHART, lambda role: f"pubkey: {PB}\n" if role == "pulpbot" else None)
        lines = [{"owner": "pulpbot", "channel": BENCH, "root": r["id"]}]
        t.plan(org, lines, {r["id"]: th}, COS, NOW, counting)
        self.assertEqual(len(calls), len(set(calls)))  # no event checked twice across verified, blocked and moved
        self.assertLessEqual(len(calls), 6)  # root, block, unblock, the owner's newest post, the stalled step

    def test_memo_keys_on_the_whole_event(self):
        good = ev(None, PB, NOW, "working")
        check = t.memo(t.verify_event)
        self.assertTrue(check(good))
        self.assertFalse(check(dict(good, content="tampered")))  # same id, other content: checked on its own

    def test_routine_line_once_per_interval_and_failures_wake_once_an_hour(self):
        fake = Fake({}, promises())
        self.assertIn("Routine:", self.tick(fake, NOW))
        self.assertNotIn("Routine:", self.tick(fake, NOW + 600))
        self.assertIn("Routine:", self.tick(fake, NOW + H))

        class Broken(Fake):
            def read(self, path):
                raise OSError("down")
        b = Broken({}, "")
        self.assertIn("Tick check failed (promises)", self.tick(b, NOW + 2 * H))
        self.assertNotIn("Tick check failed", self.tick(b, NOW + 2 * H + 600))

    def test_the_deployment_declares_the_watcher_key(self):
        import yaml
        with open(os.path.join(REPO_ROOT, "deploy", "buzz-agents", "cos-rh-deployment.yaml")) as f:
            d = yaml.safe_load(f)
        env = {e["name"]: e.get("value") for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertIn("PROMISE_WATCHER_KEY", env)
        image = d["spec"]["template"]["spec"]["containers"][0]["image"]
        if "v0.1." not in image:  # from v0.2.0 on, cos-tick runs: the key must be set
            self.assertRegex(env["PROMISE_WATCHER_KEY"], r"^[0-9a-f]{64}$")

    def test_the_real_promise_list_parses(self):
        with open(os.path.join(REPO_ROOT, ".buzz", "staff", "promises.md")) as f:
            bad = [l for l in f.read().splitlines() if l.startswith("- owner: ") and not t.PROMISE.match(l)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
