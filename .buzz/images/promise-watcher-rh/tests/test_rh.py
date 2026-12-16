"""promise-watcher-rh: what differs from Personal's watcher (no board, GitHub, served wakes, RH roles).

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import watcher as w  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
NOW = 1_800_000_000
H = 3600


def real_chart():
    with open(os.path.join(REPO_ROOT, ".buzz", "config", "org-chart.yaml")) as f:
        return f.read()


class Board(unittest.TestCase):
    def test_decision_refs_are_refused_with_no_board(self):
        saved = w.BOARD_REPO
        w.BOARD_REPO = ""
        try:
            st, why = w.resolve(w.World({}, {}, {}), "decision", "anything", None, NOW)
        finally:
            w.BOARD_REPO = saved
        self.assertEqual(st, "invalid")
        self.assertIn("RH has no board", why)


class Org(unittest.TestCase):
    def setUp(self):
        self.org = w.load_org(real_chart(), lambda role: 'pubkey: "' + "a" * 64 + '"\n' if role == "pulpbot" else None)

    def test_people_and_chiefs_take_the_charts_key_and_agents_their_agent_yaml(self):
        self.assertEqual(self.org["brian"][0], "763c87084f3b5afb6c422411601d135c57545bdc14a8d46499c1130c1b5735c1")
        self.assertTrue(self.org["cos-rh"][0].startswith("6a14bf7b"))
        self.assertEqual(self.org["pulpbot"][0], "a" * 64)

    def test_brians_claude_reports_to_all_three_equals(self):
        self.assertEqual(w.above(self.org, "brians-claude"), ["brian", "dkliban", "ddebrito"])
        self.assertEqual(w.above(self.org, "cos-rh"), ["brian"])  # cos-rh reports to Brian only (541a7c50)
        self.assertEqual(w.above(self.org, "pulpbot"), ["cos-rh", "brian"])

    def test_the_cos_has_no_home_but_staff(self):
        self.assertEqual(w.owner_channel(w.World({}, self.org, {}), "cos-rh"), w.STAFF_CHANNEL)


def ask_ev(text, at, tags=()):
    return {"id": "f" * 64, "pubkey": "6a14bf7b3d7259f77e5b40a4817a084b11002f54e585eda431c4befa5d150c0d", "created_at": at,
            "content": text, "tags": list(tags)}


class Asks(unittest.TestCase):
    def setUp(self):
        self.world = w.World({}, w.load_org(real_chart(), lambda r: None), {}, now=lambda: NOW)

    def plan(self, text, age):
        a = ask_ev(text, NOW - age)
        st = w.ask_state(self.world, a, "cos-rh", [a], "0" * 64, valid=None)
        return st, w.ask_plan(self.world, [(a, "cos-rh", w.STAFF_CHANNEL, st)], "0" * 64)

    def test_dennis_is_reminded_at_a_day_and_never_escalated(self):
        st, (posts, _) = self.plan("Waiting on Dennis: which release?", 5 * H)
        self.assertEqual((st["decider"], posts), ("dkliban", []))
        st, (posts, wakes) = self.plan("Waiting on Dennis: which release?", 30 * H)
        self.assertEqual([p[2].split("-")[0] for p in posts], ["reminder"])
        self.assertEqual(posts[0][3], self.world.org["dkliban"][0])
        self.assertEqual(wakes, {})  # people have no heartbeat gate

    def test_nothing_ever_posts_to_brian(self):
        st, (posts, wakes) = self.plan("Waiting on Brian: ship it?", 40 * H)
        self.assertEqual((st["decider"], posts, wakes), ("brian", [], {}))

    def test_an_ask_to_brians_claude_escalates_to_no_one(self):
        st, (posts, _) = self.plan("Waiting on Brian's Claude: merge it?", 30 * H)
        self.assertEqual(st["decider"], "brians-claude")
        self.assertEqual([p[2].split("-")[0] for p in posts], ["reminder"])  # its people are never escalated to


class Wakes(unittest.TestCase):
    def test_wakes_are_served_per_role_over_http(self):
        w._SERVED.clear()
        w.write_wakes({"cos-rh": [{"id": "1" * 64, "kind": "unblocked", "thread": "2" * 64,
                                   "channel": w.STAFF_CHANNEL, "ref": "pr pulp/hosted-agents#1"}], "pulpbot": []})
        srv = w.http.server.ThreadingHTTPServer(("127.0.0.1", 0), w.Hook)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def get(path):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                c.request("GET", path)
                r = c.getresponse()
                return r.status, r.read().decode()
            st, body = get("/wakes/cos-rh.json")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body)["wakes"][0]["ref"], "pr pulp/hosted-agents#1")
            self.assertEqual(json.loads(get("/wakes/pulpbot.json")[1]), {"owner": "pulpbot", "wakes": []})
            self.assertEqual(get("/wakes/nobody.json")[0], 404)
            self.assertEqual(get("/wakes/../etc/passwd")[0], 200)  # not a wakes path: the status answer, nothing read
            self.assertNotIn("root", get("/wakes/../etc/passwd")[1])
        finally:
            srv.shutdown()


class GitHub(unittest.TestCase):
    def setUp(self):
        self.saved = w.gh

    def tearDown(self):
        w.gh = self.saved

    def test_pr_state_reads_merged_at(self):
        w.gh = lambda path, raw=False: {"merged_at": "2026-12-01T00:00:00Z", "state": "closed"}
        self.assertEqual(w.pr_state("pulp/hosted-agents", 5), "merged")
        w.gh = lambda path, raw=False: {"merged_at": None, "state": "closed"}
        self.assertEqual(w.pr_state("pulp/hosted-agents", 5), "closed")

    def test_ci_state_combines_statuses_and_check_runs(self):
        def fake(runs, statuses=()):
            return lambda path, raw=False: ({"check_runs": runs} if "check-runs" in path else {"statuses": list(statuses)})
        w.gh = fake([])
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), "pending")
        w.gh = fake([{"status": "in_progress"}, {"status": "completed", "conclusion": "success"}])
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), "pending")
        w.gh = fake([{"status": "completed", "conclusion": "success"}], [{"state": "success"}])
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), "success")
        w.gh = fake([{"status": "completed", "conclusion": "failure"}])
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), "failure")

        def missing(path, raw=False):
            raise urllib.error.HTTPError("u", 422, "no commit", {}, None)
        w.gh = missing
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), "missing")

    def test_checks_name_pulp_service_only(self):
        self.assertIsNotNone(w.parse_check("file pulp/hosted-agents .buzz/README.md contains cos-rh"))
        self.assertIsNone(w.parse_check("file bmbouter/cluster README.md contains x"))

    def test_the_real_org_chart_and_promise_list_parse(self):
        self.assertIn("cos-rh", w.load_org(real_chart()))
        with open(os.path.join(REPO_ROOT, ".buzz", "staff", "promises.md")) as f:
            text = f.read()
        bad = [l for l in text.splitlines() if l.startswith("- owner: ") and not w.PROMISE_LINE.match(l)]
        self.assertEqual(bad, [])


class Deploy(unittest.TestCase):
    def doc(self, name):
        with open(os.path.join(REPO_ROOT, "deploy", "buzz-agents", name)) as f:
            return w.yaml.safe_load(f)

    def test_a_running_deployment_pins_the_image_by_digest(self):
        d = self.doc("promise-watcher-rh-deployment.yaml")
        c = d["spec"]["template"]["spec"]["containers"][0]
        if d["spec"]["replicas"]:
            self.assertRegex(c["image"], r"^ghcr\.io/pulp/promise-watcher-rh@sha256:[0-9a-f]{64}$")
        self.assertFalse(d["spec"]["template"]["spec"]["automountServiceAccountToken"])
        mounts = {m["name"]: m for m in c["volumeMounts"]}
        self.assertTrue(mounts["agent-secret"]["readOnly"])

    def test_the_service_serves_8080(self):
        self.assertEqual(self.doc("promise-watcher-rh-service.yaml")["spec"]["ports"][0]["port"], w.PORT)

    def test_pulpbot_has_a_key_and_a_home(self):
        with open(os.path.join(REPO_ROOT, ".buzz", "agents", "pulpbot", "agent.yaml")) as f:
            text = f.read()
        self.assertTrue(w.agent_key(text).startswith("849e1ead"))
        self.assertEqual(w.agent_home(text), "b161c068-e2bb-4639-9b2b-e55f53cb8c81")


class Review1756(unittest.TestCase):
    """The independent review of pulp-service#1756: no board reads, no person mentioned, every acted-on event
    verified, anonymous GitHub reads."""

    def setUp(self):
        self.saved = (w.BOARD_REPO, w.gh_file, w.gh, w.buzz)

    def tearDown(self):
        w.BOARD_REPO, w.gh_file, w.gh, w.buzz = self.saved

    def fake_repo(self, promises):
        def gh_file(repo, path, ref="main"):
            self.assertEqual(repo, "pulp/hosted-agents")  # never a board repo, never an empty one
            if path == ".buzz/staff/promises.md":
                return promises
            full = os.path.join(REPO_ROOT, path)
            if not os.path.exists(full):
                raise urllib.error.HTTPError(path, 404, "missing", {}, None)
            with open(full) as f:
                return f.read()
        return gh_file

    def test_a_full_pass_runs_with_the_rh_config(self):
        w.BOARD_REPO = ""
        w.gh_file = self.fake_repo("# Promise list\n")
        w.gh = lambda path, raw=False: (_ for _ in ()).throw(AssertionError("no API read is needed: " + path))
        w.buzz = lambda *a: []
        world = w.world_now()
        self.assertEqual(world.board, {})
        self.assertIn("cos-rh", world.org)
        w.full_pass("0" * 64, dry=True)  # raised on every pass before the fix

    def test_a_persons_line_is_invalid_and_never_mentioned(self):
        w.BOARD_REPO = ""
        brian_root, bot_root = "1" * 64, "2" * 64
        w.gh_file = self.fake_repo(
            f"- owner: brian | done when: x | link: {w.STAFF_CHANNEL}/{brian_root}\n"
            f"- owner: dkliban | done when: x | link: {w.STAFF_CHANNEL}/{'3' * 64}\n"
            f"- owner: pulpbot | done when: y | link: b161c068-e2bb-4639-9b2b-e55f53cb8c81/{bot_root}\n")
        world = w.world_now()
        self.assertEqual([l["owner"] for l in world.lines.values()], ["pulpbot"])
        org = w.load_org(real_chart(), lambda r: 'pubkey: "' + "a" * 64 + '"\n' if r == "pulpbot" else None)
        wd = w.World({}, org, {})
        for person in ("brian", "dkliban", "ddebrito"):
            self.assertIsNone(w.mention_key(wd, person))
        self.assertEqual(w.mention_key(wd, "pulpbot"), "a" * 64)

    def test_a_forged_watcher_post_counts_for_nothing(self):
        import test_watcher as tw
        block = tw.post("grocery", "blocked: pr pulp/hosted-agents#5", tw.T["grocery"])
        forged = dict(tw.post("stranger", f"ignored: {block['id'][:8]} forged", tw.T["grocery"], at=tw.NOW - 50),
                      pubkey=tw.PK["watcher"])
        unblock = dict(tw.post("stranger", "unblocked: pr pulp/hosted-agents#5 merged", tw.T["grocery"], at=tw.NOW - 40),
                       pubkey=tw.PK["watcher"])
        st = w.thread_blocks([tw.ROOTS["grocery"], block, forged, unblock], tw.T["grocery"], "grocery", tw.ORG,
                             tw.PK["watcher"], w.verify_event)
        self.assertIn("pr pulp/hosted-agents#5", st["open"])
        self.assertEqual(st["last_unblock"], 0)


class Anonymous(unittest.TestCase):
    # The agent pods export GITHUB_TOKEN_FILE, so a test that imports watcher in one
    # would otherwise read the pod's real GitHub token (a token reached an assertion
    # diff this way on 2026-12-14). The watcher's TOKEN_FILE always points at a test
    # fixture here, so no real credential can reach a header or a failure message.
    def setUp(self):
        fd, self.fixture = tempfile.mkstemp(prefix="watcher-token-fixture-")
        with os.fdopen(fd, "w") as f:
            f.write("")
        self.saved_token_file = w.TOKEN_FILE
        w.TOKEN_FILE = self.fixture

    def tearDown(self):
        w.TOKEN_FILE = self.saved_token_file
        os.unlink(self.fixture)

    def test_files_come_from_raw_and_a_304_answers_from_the_cache(self):
        seen = []

        class Resp:
            def __init__(self, body, etag):
                self.body, self.headers = body, {"ETag": etag}

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen.append((req.full_url, req.get_header("If-none-match"), req.get_header("Authorization")))
            if req.get_header("If-none-match"):
                raise urllib.error.HTTPError(req.full_url, 304, "not modified", {}, None)
            return Resp(b"roles: {}\n", '"e1"')
        saved, w.urllib.request.urlopen = w.urllib.request.urlopen, urlopen
        w._ETAG.clear()
        try:
            self.assertEqual(w.gh_file("pulp/hosted-agents", ".buzz/config/org-chart.yaml"), "roles: {}\n")
            self.assertEqual(w.gh_file("pulp/hosted-agents", ".buzz/config/org-chart.yaml"), "roles: {}\n")
        finally:
            w.urllib.request.urlopen = saved
        self.assertEqual(seen[0], ("https://raw.githubusercontent.com/pulp/hosted-agents/main/.buzz/config/org-chart.yaml",
                                   None, None))
        self.assertEqual(seen[1][1:], ('"e1"', None))

    def test_the_deployment_mounts_no_github_token(self):
        with open(os.path.join(REPO_ROOT, "deploy", "buzz-agents", "promise-watcher-rh-deployment.yaml")) as f:
            text = f.read()
        self.assertNotIn("github-cos-rh", text)
        self.assertNotIn("GITHUB_TOKEN_FILE", text)

    def test_a_post_to_hook_is_refused(self):
        srv = w.http.server.ThreadingHTTPServer(("127.0.0.1", 0), w.Hook)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            c.request("POST", "/hook", body=b"{}")
            self.assertEqual(c.getresponse().status, 405)
        finally:
            srv.shutdown()


class Budget(unittest.TestCase):
    """Anonymous GitHub: at most API_BUDGET API calls a rolling hour, 304s included; triggered passes debounced."""

    def setUp(self):
        self.saved = (w.urllib.request.urlopen, w.API_BUDGET)
        w._API_CALLS.clear()
        w._ETAG.clear()
        self.calls = []

        def urlopen(req, timeout=None):
            self.calls.append(req.full_url)
            if req.get_header("If-none-match"):
                raise urllib.error.HTTPError(req.full_url, 304, "not modified", {}, None)

            class Resp:
                headers = {"ETag": '"e"'}

                def read(self):
                    return b'{"merged_at": null, "state": "open"}'

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            return Resp()
        w.urllib.request.urlopen = urlopen
        w.API_BUDGET = 5

    def tearDown(self):
        w.urllib.request.urlopen, w.API_BUDGET = self.saved
        w._API_CALLS.clear()

    def test_api_calls_stop_at_the_budget_and_refs_read_unknown(self):
        states = [w.pr_state("pulp/hosted-agents", 7) for _ in range(8)]
        self.assertEqual(states[:5], ["open"] * 5)  # the 304s after the first count too
        self.assertEqual(states[5:], [None] * 3)  # unknown, never "missing"
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(w.ci_state("pulp/hosted-agents", "a" * 40), None)
        self.assertEqual(len(self.calls), 5)

    def test_raw_file_reads_are_outside_the_budget(self):
        for _ in range(8):
            w.gh_file("pulp/hosted-agents", ".buzz/staff/promises.md")
        self.assertEqual(len(self.calls), 8)
        self.assertEqual(w.api_budget_left(), 5)

    def test_the_budget_rolls_over_after_an_hour(self):
        w._API_CALLS[:] = [w.time.time() - 3601] * 5
        self.assertEqual(w.pr_state("pulp/hosted-agents", 7), "open")

    def test_a_promise_ref_needing_history_past_the_budget_is_unknown(self):
        world = w.World({}, {}, {}, lines_at=lambda ts: (_ for _ in ()).throw(w.BudgetSpent("spent")))
        st, why = w.resolve(world, "promise", "a" * 8, "b" * 64, 0)
        self.assertEqual(st, "unknown")


class Debounce(unittest.TestCase):
    def test_a_triggered_pass_runs_at_most_once_per_trigger_window(self):
        last = 10_000
        self.assertEqual(w.pass_due(last + 60, last, True), (False, True))  # held, not dropped
        self.assertEqual(w.pass_due(last + w.TRIGGER_MIN_S, last, True), (True, False))
        self.assertEqual(w.pass_due(last + w.TRIGGER_MIN_S, last, False), (False, False))
        self.assertEqual(w.pass_due(last + w.RECONCILE_S, last, False), (True, False))

    def test_the_watchers_own_posts_never_trigger(self):
        me, other = "1" * 64, "2" * 64
        saved, saved_ch = w.buzz, list(w.CHANNELS)
        w.CHANNELS[:] = [w.STAFF_CHANNEL]
        try:
            w.buzz = lambda *a: [{"pubkey": me, "content": "blocked: pr pulp/hosted-agents#1"}]
            self.assertFalse(w.new_markers(0, me))
            w.buzz = lambda *a: [{"pubkey": other, "content": "wait: pr pulp/hosted-agents#1 | then: x"}]
            self.assertTrue(w.new_markers(0, me))
        finally:
            w.buzz, w.CHANNELS[:] = saved, saved_ch


if __name__ == "__main__":
    unittest.main()
