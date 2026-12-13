"""Freshness (no silent stops; Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops, B1 to B3).

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_watcher import BOARD, KEYS, LINES, NOW, ORG, PK, sign  # noqa: E402
import watcher as w  # noqa: E402

# The copied Personal tests use decision refs as ordinary blocks; RH runs with no board (BOARD_REPO = ""), which
# test_rh.py checks. Here the board is on, so those paths stay tested.
w.BOARD_REPO = "test/board"

H = 3600
SERVICES = "07c55687-9d14-4606-a4fe-b885b4e47069"
HOMES = {"grocery": SERVICES, "todo": "11111111-2222-3333-4444-555555555555"}
EXPORT = {"id": "gpd-runs-export-brian", "owner": "grocery", "max_age": "30m", "about": "Brian's runs export",
          "github_json": {"repo": "sites/google-photos-downloader-runs", "path": "brian/export.json", "field": "exported_at"}}


def world():
    return w.World(LINES, ORG, BOARD, homes=HOMES, now=lambda: NOW)


def ev(role, content, ch, reply_to=None, at=NOW - 100):
    tags = [["h", ch]] + ([["e", reply_to, "", "root"]] if reply_to else [])
    return sign(KEYS[role][0], {"pubkey": PK[role], "created_at": at, "kind": 9, "tags": tags, "content": content})


def outputs(doc=None, agent_docs=None):
    return w.load_outputs(doc if doc is not None else {"outputs": [EXPORT]}, agent_docs or {}, ORG, HOMES)


class Declarations(unittest.TestCase):
    def test_config_agent_yaml_and_liveness(self):
        out, problems = outputs({"outputs": [EXPORT], "liveness": {"owner": "cos-rh", "max_age": "20m"}},
                                {"grocery": {"in_service": True},
                                 "todo": {"in_service": True, "outputs": [{"id": "todo-digest", "max_age": "2h",
                                                       "github_branch": {"repo": "sites/todo", "branch": "main"}}]}})
        self.assertEqual(problems, [])
        self.assertEqual([(o["id"], o["owner"], o["max_age"]) for o in out],
                         [("gpd-runs-export-brian", "grocery", 1800), ("todo-digest", "todo", 7200),
                          ("liveness-grocery", "cos-rh", 1200), ("liveness-todo", "cos-rh", 1200)])
        self.assertEqual(out[0]["source"], ("github_json", "sites/google-photos-downloader-runs", "brian/export.json",
                                            "exported_at", "main"))
        self.assertEqual(out[2]["source"], ("liveness", "grocery"))

    def test_a_staged_agent_is_not_watched(self):
        """No in_service: true in the agent.yaml means no pod yet (launch check adds it), so no liveness
        output: watching a staged agent pages stale on Connection refused (#staff 63afbab8, 2026-12-13)."""
        out, problems = outputs({"liveness": {"owner": "cos-rh", "max_age": "20m"}},
                                {"grocery": {}, "todo": {"in_service": False}})
        self.assertEqual(out, [])
        self.assertEqual(problems, [])
        out, problems = outputs({"liveness": {"owner": "cos-rh", "max_age": "20m"}},
                                {"grocery": {"in_service": True}})
        self.assertEqual([o["id"] for o in out], ["liveness-grocery"])
        self.assertEqual(problems, [])

    def test_bad_declarations_are_reported_not_read(self):
        bad = [dict(EXPORT, owner="brian"), dict(EXPORT, id="liveness-x"), dict(EXPORT, max_age="5m"),
               dict(EXPORT, github_branch={"repo": "a/b"}), dict(EXPORT, github_json={"repo": "../x", "path": "a", "field": "t"}),
               dict(EXPORT, github_json=dict(EXPORT["github_json"], path="../a")), dict(EXPORT, about="a`b")]
        out, problems = outputs({"outputs": bad})
        self.assertEqual((out, len(problems)), ([], len(bad)))
        out, problems = outputs({"outputs": [EXPORT, EXPORT]})
        self.assertEqual((len(out), len(problems)), (1, 1))


class States(unittest.TestCase):
    def setUp(self):
        w._UNREAD.clear()

    def test_age_against_max(self):
        out, _ = outputs()
        st = w.output_states(out, NOW, read=lambda src: (NOW - 600, None))
        self.assertEqual(st["gpd-runs-export-brian"][0], False)
        st = w.output_states(out, NOW, read=lambda src: (NOW - 2 * H, None))
        self.assertEqual(st["gpd-runs-export-brian"][:2], (True, 2 * H))

    def test_unreadable_is_stale_only_after_the_max_age(self):
        out, _ = outputs()
        st = w.output_states(out, NOW, read=lambda src: (None, "HTTP 403"))
        self.assertIsNone(st["gpd-runs-export-brian"][0])
        st = w.output_states(out, NOW + 1801, read=lambda src: (None, "HTTP 403"))
        self.assertTrue(st["gpd-runs-export-brian"][0])
        self.assertIn("unreadable for 30 min (HTTP 403)", st["gpd-runs-export-brian"][2])
        w.output_states(out, NOW + 1900, read=lambda src: (NOW + 1800, None))
        self.assertEqual(w._UNREAD, {})

    def test_raw_errors_never_carry_what_promise_check_refuses(self):
        # an urlopen error prints as "<urlopen error ...>": promise-check drops a wake whose ref holds < or >
        out, _ = outputs()
        why = "URLError: <urlopen error [Errno -2] Name `x` not known>\nmore"
        w.output_states(out, NOW, read=lambda src: (None, why))
        st = w.output_states(out, NOW + 1801, read=lambda src: (None, why))
        self.assertNotRegex(st["gpd-runs-export-brian"][2], r"[<>`\x00-\x1f]")
        self.assertIn("urlopen error [Errno -2] Name x not known", st["gpd-runs-export-brian"][2])
        root = ev("watcher", "stale: gpd-runs-export-brian x", SERVICES, at=NOW - 300)
        threads = w.stale_threads(world(), lambda ch: [root] if ch == SERVICES else [], lambda ch, r: [root],
                                  PK["watcher"], out)
        _, wakes = w.freshness_plan(world(), out, st, threads, PK["watcher"])
        ref = wakes["grocery"][0]["ref"]
        self.assertRegex(ref, r"\A[^\x00-\x1f\x7f<>`]{1,200}\Z")  # promise-check's TEXT


class Plan(unittest.TestCase):
    def plan(self, stale, posts=(), thread=(), out=None, age=0):
        out = out or outputs()[0]
        st = {o["id"]: (stale, age, "last moved 2 h ago, max 30 min") for o in out}
        threads = w.stale_threads(world(), lambda ch: [p for p in posts if w.channel_of(p) == ch],
                                  lambda ch, root: list(thread), PK["watcher"], out)
        return w.freshness_plan(world(), out, st, threads, PK["watcher"])

    def test_stale_posts_once_top_level_to_the_owner(self):
        self.assertEqual(self.plan(False), ([], {}))
        posts, wakes = self.plan(True)
        self.assertEqual([(p[0], p[1], p[2]) for p in posts], [(SERVICES, None, PK["grocery"])])
        self.assertTrue(posts[0][3].startswith("stale: gpd-runs-export-brian last moved 2 h ago, max 30 min\ngrocery: "))
        st = ev("watcher", posts[0][3], SERVICES, at=NOW - 300)
        posts, wakes = self.plan(True, [st], [st])
        self.assertEqual(posts, [])
        self.assertEqual(wakes, {"grocery": [{"id": st["id"], "kind": "stale", "thread": st["id"], "channel": SERVICES,
                                              "ref": "gpd-runs-export-brian last moved 2 h ago, max 30 min"}]})
        reply = ev("grocery", "looking", SERVICES, st["id"], at=NOW - 60)
        self.assertEqual(self.plan(True, [st], [st, reply]), ([], {}))

    def test_fresh_again_closes_the_thread(self):
        st = ev("watcher", "stale: gpd-runs-export-brian x", SERVICES, at=NOW - 300)
        posts, _ = self.plan(False, [st], [st])
        self.assertEqual([(p[1], p[3].split(" ")[:2]) for p in posts], [(st["id"], ["fresh:", "gpd-runs-export-brian"])])
        fr = ev("watcher", posts[0][3], SERVICES, st["id"], at=NOW - 60)
        self.assertEqual(self.plan(False, [st], [st, fr]), ([], {}))
        posts, _ = self.plan(True, [st], [st, fr])  # stale again: a new top level post
        self.assertEqual([p[1] for p in posts], [None])

    def test_hysteresis(self):
        st = ev("watcher", "stale: gpd-runs-export-brian x", SERVICES, at=NOW - 5 * H)
        # just under the max age is not fresh enough to close the thread, and changes nothing this pass
        self.assertEqual(self.plan(False, [st], [st], age=1700), ([], {}))
        posts, _ = self.plan(False, [st], [st], age=900)
        self.assertEqual([p[3].split(" ")[0] for p in posts], ["fresh:"])
        # unreadable for now: an open thread stays stale, so the wake and the escalation go on
        posts, wakes = self.plan(None, [st], [st], age=None)
        self.assertEqual([p[3].split(" ")[0] for p in posts], ["escalated:"])
        self.assertIn("unreadable for now", wakes["grocery"][0]["ref"])
        # unreadable for now with no thread: nothing yet
        self.assertEqual(self.plan(None, age=None), ([], {}))

    def test_escalates_once_after_four_hours_of_owner_silence(self):
        st = ev("watcher", "stale: gpd-runs-export-brian x", SERVICES, at=NOW - 5 * H)
        posts, _ = self.plan(True, [st], [st])
        self.assertEqual([(p[1], p[2]) for p in posts], [(st["id"], PK["cos-rh"])])
        self.assertTrue(posts[0][3].startswith("escalated: stale gpd-runs-export-brian to cos-rh"))
        esc = ev("watcher", posts[0][3], SERVICES, st["id"], at=NOW - 60)
        posts, wakes = self.plan(True, [st], [st, esc])
        self.assertEqual(posts, [])
        self.assertEqual(wakes["cos-rh"][0]["id"], esc["id"])

    def test_forged_and_other_keys_posts_are_not_state(self):
        st = ev("watcher", "stale: gpd-runs-export-brian x", SERVICES, at=NOW - 300)
        forged = dict(st, content="stale: gpd-runs-export-brian y")
        posts, _ = self.plan(True, [forged], [forged])
        self.assertEqual([p[1] for p in posts], [None])
        other = ev("grocery", "fresh: gpd-runs-export-brian", SERVICES, st["id"], at=NOW - 60)
        self.assertEqual(self.plan(True, [st], [st, other])[0], [])  # not closed by anyone but the watcher

    def test_liveness_goes_to_the_cos_in_staff(self):
        out, _ = outputs({"liveness": {"owner": "cos-rh", "max_age": "20m"}},
                         {"grocery": {"in_service": True}, "todo": {"in_service": True}})
        posts, _ = self.plan(True, out=out)
        self.assertEqual(sorted((p[0], p[2]) for p in posts), [(w.STAFF_CHANNEL, PK["cos-rh"])] * 2)
        self.assertTrue(all(p[3].startswith("stale: liveness-") for p in posts))


class CosHome(unittest.TestCase):
    """RH parity phase E: the CoS is a github role on the RH chart, so load_homes leaves it
    out; with_cos_home adds it back from its agent.yaml so liveness-cos-rh exists and its
    own outputs are read."""

    def test_adds_the_cos_home_from_its_agent_yaml(self):
        text = "display_name: cos-rh\nhome_channel: " + w.STAFF_CHANNEL + "\n"
        self.assertEqual(w.with_cos_home({}, text), {"cos-rh": w.STAFF_CHANNEL})
        self.assertEqual(w.with_cos_home({"cos-rh": "other"}, text), {"cos-rh": "other"})  # never overrides
        self.assertEqual(w.with_cos_home({}, "display_name: cos-rh\n"), {})  # no home_channel named

    def test_liveness_output_for_the_cos(self):
        docs = {"grocery": {"in_service": True}, "todo": {"in_service": True}, "cos-rh": {"in_service": True}}
        out, problems = w.load_outputs({"liveness": {"owner": "cos-rh", "max_age": "20m"}},
                                        docs, ORG, {**HOMES, "cos-rh": w.STAFF_CHANNEL})
        cos = [o for o in out if o["id"] == "liveness-cos-rh"]
        self.assertEqual([o["source"] for o in cos], [("liveness", "cos-rh")])
        self.assertEqual(sorted(o["id"] for o in out), ["liveness-cos-rh", "liveness-grocery", "liveness-todo"])
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
