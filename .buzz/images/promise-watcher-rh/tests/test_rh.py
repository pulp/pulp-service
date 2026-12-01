"""promise-watcher-rh: what differs from Personal's watcher (no board, GitHub, served wakes, RH roles).

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import http.client
import json
import os
import sys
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
        self.assertEqual(w.above(self.org, "pulpbot")[:2], ["cos-rh", "brians-claude"])
        self.assertEqual(set(w.above(self.org, "pulpbot")[2:]), {"brian", "dkliban", "ddebrito"})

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
                                   "channel": w.STAFF_CHANNEL, "ref": "pr pulp/pulp-service#1"}], "pulpbot": []})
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
            self.assertEqual(json.loads(body)["wakes"][0]["ref"], "pr pulp/pulp-service#1")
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
        self.assertEqual(w.pr_state("pulp/pulp-service", 5), "merged")
        w.gh = lambda path, raw=False: {"merged_at": None, "state": "closed"}
        self.assertEqual(w.pr_state("pulp/pulp-service", 5), "closed")

    def test_ci_state_combines_statuses_and_check_runs(self):
        def fake(runs, statuses=()):
            return lambda path, raw=False: ({"check_runs": runs} if "check-runs" in path else {"statuses": list(statuses)})
        w.gh = fake([])
        self.assertEqual(w.ci_state("pulp/pulp-service", "a" * 40), "pending")
        w.gh = fake([{"status": "in_progress"}, {"status": "completed", "conclusion": "success"}])
        self.assertEqual(w.ci_state("pulp/pulp-service", "a" * 40), "pending")
        w.gh = fake([{"status": "completed", "conclusion": "success"}], [{"state": "success"}])
        self.assertEqual(w.ci_state("pulp/pulp-service", "a" * 40), "success")
        w.gh = fake([{"status": "completed", "conclusion": "failure"}])
        self.assertEqual(w.ci_state("pulp/pulp-service", "a" * 40), "failure")

        def missing(path, raw=False):
            raise urllib.error.HTTPError("u", 422, "no commit", {}, None)
        w.gh = missing
        self.assertEqual(w.ci_state("pulp/pulp-service", "a" * 40), "missing")

    def test_checks_name_pulp_service_only(self):
        self.assertIsNotNone(w.parse_check("file pulp/pulp-service .buzz/README.md contains cos-rh"))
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
        self.assertTrue(mounts["github-token"]["readOnly"] and mounts["agent-secret"]["readOnly"])

    def test_the_service_and_policy_serve_8080_to_agent_pods_only(self):
        svc, pol = self.doc("promise-watcher-rh-service.yaml"), self.doc("promise-watcher-rh-networkpolicy.yaml")
        self.assertEqual(svc["spec"]["ports"][0]["port"], w.PORT)
        self.assertEqual(pol["spec"]["ingress"][0]["from"], [{"podSelector": {"matchLabels": {"app": "buzz-agent"}}}])

    def test_pulpbot_has_a_key_and_a_home(self):
        with open(os.path.join(REPO_ROOT, ".buzz", "agents", "pulpbot", "agent.yaml")) as f:
            text = f.read()
        self.assertTrue(w.agent_key(text).startswith("849e1ead"))
        self.assertEqual(w.agent_home(text), "b161c068-e2bb-4639-9b2b-e55f53cb8c81")


if __name__ == "__main__":
    unittest.main()
