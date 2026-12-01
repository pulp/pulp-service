"""cos-tick: stall escalation up the RH org chart by code, never to a person.

Run: python3 -m unittest discover -s .buzz/images/buzz-agent-cos-rh/tests
"""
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
COS = "6a14bf7b3d7259f77e5b40a4817a084b11002f54e585eda431c4befa5d150c0d"
BC = "b2c27984dfa4d40e8a221f76015b51202856735a3e65df03e374114419d2b4db"
PB = "849e1ead3d5b32f9867673c57b4780cd4b5c9aa986496a712b5a79f3a1c3aa51"
WATCH = "9" * 64
STAFF = "ab32a1ee-7b21-4187-a556-de579d1c6a7a"
BENCH = "b161c068-e2bb-4639-9b2b-e55f53cb8c81"
R1, R2 = "1" * 64, "2" * 64
PEOPLE_KEYS = {"763c87084f3b5afb6c422411601d135c57545bdc14a8d46499c1130c1b5735c1",
               "643fc9b6baf936feaa6b8dc3951948de4fb3bc16eef0ec08b5f00b11db84d710",
               "84fc6f8fd8b69388481a16467564845ed2d9d8f351a33e444453c81c6afa06bd"}


def chart():
    with open(os.path.join(REPO_ROOT, ".buzz", "config", "org-chart.yaml")) as f:
        return f.read()


def ev(eid, pk, at, content):
    return {"id": eid, "pubkey": pk, "created_at": at, "content": content, "tags": []}


class Fake:
    def __init__(self, threads, promises):
        self.threads, self.promises, self.sent = threads, promises, []

    def read(self, path):
        if path == ".buzz/config/org-chart.yaml":
            return chart()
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


PB_LINE = f"- owner: pulpbot | done when: the bench passes | link: {BENCH}/{R1}\n"
COS_LINE = f"- owner: cos-rh | done when: PulpBot is benched | link: {STAFF}/{R2}\n"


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

    def test_a_quiet_agent_promise_is_cos_rhs_first_then_brians_claude_a_day_later(self):
        fake = Fake({R1: [ev(R1, PB, NOW - 5 * H, "promise")]}, promises(PB_LINE))
        out = self.tick(fake, NOW)
        self.assertEqual(len(fake.sent), 1)
        self.assertNotIn("--mention", fake.sent[0])  # cos-rh is the tick's own key: a brief line, not a mention
        self.assertIn("Stalled promise: pulpbot's 11111111", out)
        content = fake.sent[0][fake.sent[0].index("--content") + 1]
        self.assertTrue(content.startswith("stalled: pulpbot 11111111 "))
        fake.threads[R1].append(ev("a" * 64, COS, NOW, content))
        fake.sent.clear()
        self.tick(fake, NOW + 2 * H)
        self.assertEqual(fake.sent, [])  # once per step
        self.tick(fake, NOW + 25 * H)
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(fake.sent[0][fake.sent[0].index("--mention") + 1], BC)
        fake.threads[R1].append(ev("b" * 64, COS, NOW + 25 * H, fake.sent[0][fake.sent[0].index("--content") + 1]))
        fake.sent.clear()
        self.tick(fake, NOW + 80 * H)
        self.assertEqual(fake.sent, [])  # the chain stops at Brian's Claude: never a person

    def test_cos_rhs_own_quiet_promise_goes_to_brians_claude(self):
        fake = Fake({R2: [ev(R2, COS, NOW - 5 * H, "promise")]}, promises(COS_LINE))
        out = self.tick(fake, NOW)
        self.assertEqual(fake.sent[0][fake.sent[0].index("--mention") + 1], BC)
        self.assertIn("Stalled promise: your 22222222", out)

    def test_no_mention_ever_names_a_person(self):
        fake = Fake({R1: [ev(R1, PB, NOW - 50 * H, "p")], R2: [ev(R2, COS, NOW - 50 * H, "p")]}, promises(PB_LINE, COS_LINE))
        for h in range(0, 200, 6):
            self.tick(fake, NOW + h * H)
            for a in fake.sent:
                if a[a.index("--channel") + 1] and "--mention" in a:
                    self.assertNotIn(a[a.index("--mention") + 1], PEOPLE_KEYS)
                fake.threads[a[a.index("--reply-to") + 1]].append(ev(os.urandom(32).hex(), COS, NOW + h * H, a[a.index("--content") + 1]))
            fake.sent.clear()

    def test_the_owner_posting_or_a_block_or_verified_holds_it(self):
        for thread in ([ev(R1, PB, NOW - 9 * H, "p"), ev("c" * 64, PB, NOW - 1 * H, "working on it")],
                       [ev(R1, PB, NOW - 9 * H, "p"), ev("c" * 64, PB, NOW - 8 * H, "blocked: pr pulp/pulp-service#5")],
                       [ev(R1, PB, NOW - 9 * H, "p"), ev("c" * 64, COS, NOW - 8 * H, "verified")],
                       [ev(R1, PB, NOW - 9 * H, "p"), ev("c" * 64, PB, NOW - 8 * H, "blocked: until 2027-02-01T00:00Z release")]):
            fake = Fake({R1: thread}, promises(PB_LINE))
            self.tick(fake, NOW)
            self.assertEqual(fake.sent, [], thread[-1]["content"])

    def test_the_watchers_unblock_ends_a_block_and_counts_as_movement(self):
        thread = [ev(R1, PB, NOW - 30 * H, "p"), ev("c" * 64, PB, NOW - 29 * H, "blocked: pr pulp/pulp-service#5"),
                  ev("d" * 64, WATCH, NOW - 2 * H, "unblocked: pr pulp/pulp-service#5 merged")]
        fake = Fake({R1: thread}, promises(PB_LINE))
        self.tick(fake, NOW)
        self.assertEqual(fake.sent, [])
        self.tick(fake, NOW + 3 * H)
        self.assertEqual(len(fake.sent), 1)

    def test_an_unblock_from_another_key_does_not_count(self):
        thread = [ev(R1, PB, NOW - 30 * H, "p"), ev("c" * 64, PB, NOW - 29 * H, "blocked: pr pulp/pulp-service#5"),
                  ev("d" * 64, "8" * 64, NOW - 20 * H, "unblocked: pr pulp/pulp-service#5 merged")]
        fake = Fake({R1: thread}, promises(PB_LINE))
        self.tick(fake, NOW)
        self.assertEqual(fake.sent, [])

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

    def test_the_real_promise_list_parses(self):
        with open(os.path.join(REPO_ROOT, ".buzz", "staff", "promises.md")) as f:
            bad = [l for l in f.read().splitlines() if l.startswith("- owner: ") and not t.PROMISE.match(l)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
