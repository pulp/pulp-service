"""Waits and asks (no silent stops; Brian, 2026-12-01, #staff 8c76ebc5, goal upkeep/no-silent-stops, C1 and A2, A3).

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_watcher import BOARD, CH, KEYS, LINES, NOW, ORG, PK, T, post, sign  # noqa: E402
import watcher as w  # noqa: E402

# The copied Personal tests use decision refs as ordinary blocks; RH runs with no board (BOARD_REPO = ""), which
# test_rh.py checks. Here the board is on, so those paths stay tested.
w.BOARD_REPO = "test/board"

H = 3600
SHA = "a" * 40


def ev(role, content, reply_to=None, at=NOW - 100, mention=None, key=None):
    tags = [["h", CH]] + ([["e", reply_to, "", "root"]] if reply_to else []) + ([["p", mention]] if mention else [])
    return sign(KEYS[key or role][0], {"pubkey": PK[role], "created_at": at, "kind": 9, "tags": tags, "content": content})


def world(prs=None, ci=None, check=None, asks=None):
    prs = prs or {}
    return w.World(LINES, ORG, BOARD, pr_state=lambda repo, n: prs.get(f"{repo}#{n}", "missing"),
                   check_state=check, now=lambda: NOW, asks=asks, ci_state=lambda repo, sha: (ci or {}).get(sha, "missing"))


def waits(p, replies=(), owner="grocery", **kw):
    return w.wait_plan(world(**kw), [(p, owner, CH, [p] + list(replies))], PK["watcher"])


class Waits(unittest.TestCase):
    def test_a_wait_that_resolves_wakes_its_owner_with_the_step(self):
        p = ev("grocery", "wait: pr pulp/hosted-agents#9 | then: ship grocery", at=NOW - 600)
        self.assertEqual(waits(p, prs={"pulp/hosted-agents#9": "open"}), ([], {}))
        posts, wakes = waits(p, prs={"pulp/hosted-agents#9": "merged"})
        self.assertEqual(len(posts), 1)
        ch, thread, mid, pk, text = posts[0]
        self.assertEqual((ch, thread, mid, pk), (CH, p["id"], "woke", PK["grocery"]))
        self.assertTrue(text.startswith("woke: pr pulp/hosted-agents#9 merged\n"))
        self.assertIn("ship grocery", text)
        woke = ev("watcher", text, p["id"], at=NOW - 50)
        posts, wakes = waits(p, [woke], prs={"pulp/hosted-agents#9": "merged"})
        self.assertEqual(posts, [])
        self.assertEqual(wakes, {"grocery": [{"id": woke["id"], "kind": "wait", "thread": p["id"], "channel": CH,
                                             "ref": "pr pulp/hosted-agents#9 merged", "then": "ship grocery"}]})
        moved = ev("grocery", "shipping now", p["id"], at=NOW - 10)
        self.assertEqual(waits(p, [woke, moved]), ([], {}))

    def test_a_wait_times_out_after_seven_days(self):
        p = ev("grocery", "wait: pr pulp/hosted-agents#9 | then: look again", at=NOW - 7 * 86400 - 1)
        posts, _ = waits(p, prs={"pulp/hosted-agents#9": "open"})
        self.assertTrue(posts[0][4].startswith("woke: pr pulp/hosted-agents#9 timed out"))

    def test_the_new_refs(self):
        p = ev("grocery", f"wait: ci pulp/hosted-agents {SHA} | then: read the run", at=NOW - 600)
        self.assertEqual(waits(p, ci={SHA: "pending"}), ([], {}))
        self.assertTrue(waits(p, ci={SHA: "failure"})[0][0][4].startswith(f"woke: ci pulp/hosted-agents {SHA} CI finished: failure"))
        p = ev("grocery", "wait: until 2026-01-01T00:00Z | then: x", at=NOW - 600)
        self.assertTrue(waits(p)[0][0][4].startswith("ignored:"))  # before the post
        f = ev("grocery", "wait: file pulp/hosted-agents a.md contains done | then: y", at=NOW - 600)
        posts, _ = waits(f, check=lambda text: (True, "pulp/hosted-agents a.md on main holds it"))
        self.assertTrue(posts[0][4].startswith("woke: file pulp/hosted-agents a.md contains done pulp/hosted-agents a.md on main holds it"))
        self.assertEqual(waits(f, check=lambda text: (False, "not there")), ([], {}))

    def test_a_bad_shape_is_ignored_once(self):
        p = ev("grocery", "wait: when the export is back", at=NOW - 600)
        posts, _ = waits(p)
        self.assertTrue(posts[0][4].startswith(f"ignored: {p['id'][:8]} a wait is exactly"))
        ign = ev("watcher", posts[0][4], p["id"], at=NOW - 50)
        self.assertEqual(waits(p, [ign]), ([], {}))

    def test_withdrawn_by_the_owner_ends_it_and_forgeries_count_for_nothing(self):
        p = ev("grocery", "wait: pr pulp/hosted-agents#9 | then: ship", at=NOW - 600)
        wd = ev("grocery", "withdrawn: not needed", p["id"], at=NOW - 60)
        self.assertEqual(waits(p, [wd], prs={"pulp/hosted-agents#9": "merged"}), ([], {}))
        other = ev("todo", "withdrawn: not needed", p["id"], at=NOW - 60)
        self.assertEqual(len(waits(p, [other], prs={"pulp/hosted-agents#9": "merged"})[0]), 1)
        forged = dict(p, content="wait: pr pulp/hosted-agents#10 | then: ship")
        self.assertEqual(waits(forged, prs={"pulp/hosted-agents#10": "merged"}), ([], {}))


def ask_of(asker, text, at, mention=None, reply_to=None):
    return ev(asker, text, reply_to, at=at, mention=mention)


def asks(a, asker, replies=(), at_world=None):
    wd = at_world or world()
    st = w.ask_state(wd, a, asker, [a] + list(replies), PK["watcher"])
    return st, w.ask_plan(wd, [(a, asker, CH, st)], PK["watcher"])


class Asks(unittest.TestCase):
    def test_reminder_at_four_hours_then_escalation_at_a_day(self):
        a = ask_of("grocery", "Waiting on CoS: may I add the list?", NOW - 3 * H, mention=PK["cos-rh"])
        st, (posts, wakes) = asks(a, "grocery")
        self.assertEqual(st["decider"], "cos-rh")
        self.assertEqual(posts, [])
        self.assertEqual(wakes["cos-rh"][0]["id"], a["id"])  # an agent's mention wakes no one; the file does
        a = ask_of("grocery", "Waiting on CoS: may I add the list?", NOW - 5 * H, mention=PK["cos-rh"])
        st, (posts, wakes) = asks(a, "grocery")
        self.assertEqual([(p[2], p[3]) for p in posts], [(f"reminder-{a['id'][:8]}", PK["cos-rh"])])
        self.assertTrue(posts[0][4].startswith(f"reminder: ask {a['id'][:8]} to cos-rh has no answer\n"))
        rem = ev("watcher", posts[0][4], a["id"], at=NOW - H)
        st, (posts, wakes) = asks(a, "grocery", [rem])
        self.assertEqual(posts, [])
        self.assertEqual(wakes["cos-rh"][0]["id"], rem["id"])
        a = ask_of("grocery", "Waiting on CoS: may I add the list?", NOW - 25 * H, mention=PK["cos-rh"])
        rem = ev("watcher", f"reminder: ask {a['id'][:8]} to cos-rh has no answer\nx", a["id"], at=NOW - 20 * H)
        st, (posts, wakes) = asks(a, "grocery", [rem])
        self.assertEqual([(p[2], p[3]) for p in posts], [(f"escalated-{a['id'][:8]}", PK["brians-claude"])])
        esc = ev("watcher", posts[0][4], a["id"], at=NOW - 60)
        st, (posts, wakes) = asks(a, "grocery", [rem, esc])
        self.assertEqual(posts, [])
        # Brian's Claude's answer, as the escalation's target, answers it, and wakes the asker until it posts.
        ans = ev("brians-claude", "yes, add it", a["id"], at=NOW - 30)
        st, (posts, wakes) = asks(a, "grocery", [rem, esc, ans])
        self.assertEqual(st["answered"], "brians-claude")
        self.assertEqual(wakes, {"grocery": [{"id": ans["id"], "kind": "answered", "thread": a["id"], "channel": CH,
                                              "ref": f"ask {a['id'][:8]} answered by Brian's Claude"}]})
        moved = ev("grocery", "adding it", a["id"], at=NOW - 10)
        self.assertEqual(asks(a, "grocery", [rem, esc, ans, moved])[1], ([], {}))

    def test_brian_by_name_and_answered_by_him(self):
        a = ask_of("cos-rh", "Waiting on Brian: upkeep/x: build it?", NOW - 30 * H, reply_to=T["cos-rh"])
        st, (posts, wakes) = asks(a, "cos-rh", [])
        self.assertEqual(st["decider"], "brian")
        self.assertEqual((posts, wakes), ([], {}))  # every ask for Brian is on the board: no post, no mention
        before = ev("brian", "earlier word", T["cos-rh"], at=NOW - 31 * H)
        st, _ = asks(a, "cos-rh", [before])
        self.assertIsNone(st["answered"])
        yes = ev("brian", "yes", T["cos-rh"], at=NOW - H)
        st, (posts, wakes) = asks(a, "cos-rh", [yes])
        self.assertEqual((st["answered"], posts), ("brian", []))
        self.assertEqual(wakes["cos-rh"][0]["kind"], "answered")

    def test_the_name_decides_before_a_mention(self):
        a = ask_of("cos-rh", "Waiting on Brian: build it?", NOW - H, mention=PK["brians-claude"])
        self.assertEqual(asks(a, "cos-rh")[0]["decider"], "brian")
        a = ask_of("cos-rh", "Waiting on Grocery: which list?", NOW - H, mention=PK["grocery"])
        self.assertEqual(asks(a, "cos-rh")[0]["decider"], "grocery")

    def test_an_ask_naming_no_known_decider_has_no_timer(self):
        a = ask_of("grocery", "Waiting on the store: restock", NOW - 30 * H)
        self.assertEqual(asks(a, "grocery")[1], ([], {}))

    def test_blocked_on_an_ask(self):
        a = ask_of("grocery", "Waiting on CoS: x?", NOW - H, mention=PK["cos-rh"])
        st = w.ask_state(world(), a, "grocery", [a], PK["watcher"])
        self.assertEqual(w.parse_ref(f"ask {a['id'][:8]}"), (f"ask {a['id'][:8]}", "ask", a["id"][:8]))
        self.assertEqual(w.resolve(world(asks={a["id"]: st}), "ask", a["id"][:8], None, NOW), ("open", None))
        st = dict(st, answered="cos-rh")
        self.assertEqual(w.resolve(world(asks={a["id"]: st}), "ask", a["id"][:8], None, NOW), ("resolved", "answered by cos-rh"))
        self.assertEqual(w.resolve(world(), "ask", "deadbeef", None, NOW)[0], "unknown")  # not read this pass: try again
        state, why = w.resolve(world(), "ask", "deadbeef", None, NOW - w.STOP_WINDOW_S - 1)
        self.assertEqual(state, "invalid")  # unread for a whole window: the owner hears it
        self.assertIn("no ask deadbeef read in the 8 days", why)
        self.assertTrue(w.UNBLOCKED.match(f"unblocked: ask {a['id'][:8]} answered by cos"))

    def test_an_escalation_never_goes_to_brian(self):
        a = ask_of("cos-rh", "Waiting on Brian's Claude: land it?", NOW - 30 * H, mention=PK["brians-claude"])
        st, (posts, _) = asks(a, "cos-rh")
        self.assertEqual(st["decider"], "brians-claude")
        self.assertEqual([(p[2], p[3]) for p in posts], [(f"reminder-{a['id'][:8]}", PK["brians-claude"])])

    def test_a_restart_notice_is_no_answer(self):
        a = ask_of("grocery", "Waiting on CoS: x?", NOW - 5 * H, mention=PK["cos-rh"])
        back = ev("cos-rh", "Back.", a["id"], at=NOW - H)
        st, (posts, _) = asks(a, "grocery", [back])
        self.assertIsNone(st["answered"])
        self.assertEqual([p[2] for p in posts], [f"reminder-{a['id'][:8]}"])

    def test_a_forged_ask_is_not_read(self):
        a = ask_of("grocery", "Waiting on CoS: x?", NOW - 5 * H, mention=PK["cos-rh"])
        forged = dict(a, content="Waiting on CoS: y?")
        posts = {CH: [a, forged]}
        orig = w.channel_posts, w.buzz, w.CHANNELS
        w.channel_posts = lambda ch, since: posts.get(ch, [])
        w.buzz = lambda *args: [a, forged]
        w.CHANNELS = [CH]
        try:
            _, out, states = w.stop_read(world(), NOW, PK["watcher"])
        finally:
            w.channel_posts, w.buzz, w.CHANNELS = orig
        self.assertEqual([x[0]["id"] for x in out], [a["id"]])

    def test_a_backdated_ask_counts_from_when_it_was_first_read(self):
        a = ask_of("grocery", "Waiting on CoS: x?", NOW - 30 * H, mention=PK["cos-rh"])
        st = w.ask_state(world(), a, "grocery", [a], PK["watcher"], seen=NOW - 60)
        self.assertEqual((st["posted"], st["at"]), (NOW - 30 * H, NOW - 60))
        self.assertEqual(w.ask_plan(world(), [(a, "grocery", CH, st)], PK["watcher"])[0], [])
        w._ASK_SEEN.clear()
        w._ASK_PASSES[0] = 0
        self.assertIsNone(w.ask_seen(a, NOW))  # the first pass after a start trusts created_at
        b = ask_of("grocery", "Waiting on CoS: y?", NOW - 30 * H, mention=PK["cos-rh"])
        w._ASK_PASSES[0] = 1
        self.assertEqual(w.ask_seen(b, NOW), NOW)
        self.assertIsNone(w.ask_seen(a, NOW + 5))

    def test_a_repeated_ask_in_a_thread_is_the_same_ask(self):
        a = ask_of("grocery", "Waiting on CoS: x?", NOW - 30 * H, mention=PK["cos-rh"], reply_to=T["cos-rh"])
        again = ask_of("grocery", "Waiting on CoS: x, again?", NOW - 2 * H, mention=PK["cos-rh"], reply_to=T["cos-rh"])
        wd = world()
        sa = w.ask_state(wd, a, "grocery", [a, again], PK["watcher"])
        sb = w.ask_state(wd, again, "grocery", [a, again], PK["watcher"])
        out, states = w.dedupe_asks([(again, "grocery", CH, sb), (a, "grocery", CH, sa)])
        self.assertEqual([x[0]["id"] for x in out], [a["id"]])
        self.assertIs(states[again["id"]], sa)
        self.assertEqual(w.resolve(world(asks=states), "ask", again["id"][:8], None, NOW), ("open", None))
        # after the answer, a new Waiting on in the thread is a new ask
        ans = ev("cos-rh", "yes", T["cos-rh"], at=NOW - 3 * H)
        sa = w.ask_state(wd, a, "grocery", [a, ans, again], PK["watcher"])
        sb = w.ask_state(wd, again, "grocery", [a, ans, again], PK["watcher"])
        out, _ = w.dedupe_asks([(a, "grocery", CH, sa), (again, "grocery", CH, sb)])
        self.assertEqual(len(out), 2)

    def test_the_ci_ref_takes_no_dot_segments(self):
        self.assertIsNotNone(w.parse_wait_ref(f"ci pulp/hosted-agents {SHA}"))
        for bad in (f"ci ../x {SHA}", f"ci bmbouter/.. {SHA}", f"ci bmbouter/.git {SHA}"):
            self.assertIsNone(w.parse_wait_ref(bad), bad)

    def test_merge_wakes_only_into_files_that_exist(self):
        base = {"cos-rh": [], "grocery": []}
        w.merge_wakes(base, {"brians-claude": [1], "cos-rh": [2]}, {"grocery": [3]})
        self.assertEqual(base, {"cos-rh": [2], "grocery": [3]})


if __name__ == "__main__":
    unittest.main()
