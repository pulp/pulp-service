"""Promise wakes (Brian, 2026-11-18, board decisions watcher-wakes-agents and watcher-wakes-how): each owner's own
promise states, written for its heartbeat gate's promise-check.

Run: python3 -m unittest discover -s .buzz/images/promise-watcher-rh/tests
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_watcher import CH, LINES, NOW, PK, ROOTS, T, line, post, world  # noqa: E402
import watcher as w  # noqa: E402

# The copied Personal tests use decision refs as ordinary blocks; RH runs with no board (BOARD_REPO = ""), which
# test_rh.py checks. Here the board is on, so those paths stay tested.
w.BOARD_REPO = "test/board"

GROC = T["grocery"]


def wakes(evs, lines=None, owner="grocery"):
    return w.owner_wakes(world(lines=lines), {T[owner]: [ROOTS[owner]] + evs}, PK["watcher"])


class Wakes(unittest.TestCase):
    def test_every_role_but_brian_and_brians_claude_has_a_file(self):
        got = wakes([])
        self.assertEqual(sorted(got), ["cos-rh", "grocery", "todo"])
        self.assertEqual(got["grocery"], [])

    def test_an_unblock_newer_than_the_owner_wakes_it(self):
        block = post("grocery", "blocked: pr pulp/hosted-agents#9", GROC, at=NOW - 500)
        unb = post("watcher", "unblocked: pr pulp/hosted-agents#9 merged\ngrocery: work it now.", GROC, at=NOW - 400)
        got = wakes([block, unb])["grocery"]
        self.assertEqual(got, [{"id": unb["id"], "kind": "unblocked", "thread": GROC, "channel": CH,
                                "ref": "pr pulp/hosted-agents#9"}])

    def test_an_owner_post_after_the_unblock_ends_the_wake(self):
        block = post("grocery", "blocked: pr pulp/hosted-agents#9", GROC, at=NOW - 500)
        unb = post("watcher", "unblocked: pr pulp/hosted-agents#9 merged", GROC, at=NOW - 400)
        moved = post("grocery", "picked it up", GROC, at=NOW - 300)
        self.assertEqual(wakes([block, unb, moved])["grocery"], [])

    def test_a_restart_notice_is_not_the_owner_moving(self):
        block = post("grocery", "blocked: pr pulp/hosted-agents#9", GROC, at=NOW - 500)
        unb = post("watcher", "unblocked: pr pulp/hosted-agents#9 merged", GROC, at=NOW - 400)
        stop = post("grocery", "Restarting now. Back in a few minutes; anything sent meanwhile is picked up when I return.", GROC, at=NOW - 390)
        back = post("grocery", "Back.", GROC, at=NOW - 300)
        self.assertEqual([x["id"] for x in wakes([block, unb, stop, back])["grocery"]], [unb["id"]])

    def test_still_blocked_on_another_ref_does_not_wake(self):
        b1 = post("grocery", "blocked: pr pulp/hosted-agents#9", GROC, at=NOW - 500)
        b2 = post("grocery", "blocked: decision gm-certs", GROC, at=NOW - 499)
        unb = post("watcher", "unblocked: pr pulp/hosted-agents#9 merged", GROC, at=NOW - 400)
        self.assertEqual(wakes([b1, b2, unb])["grocery"], [])

    def test_an_unblock_from_anyone_else_or_forged_does_not_wake(self):
        block = post("grocery", "blocked: pr pulp/hosted-agents#9", GROC, at=NOW - 500)
        fake = post("stranger", "unblocked: pr pulp/hosted-agents#9 merged", GROC, at=NOW - 400)
        forged = dict(post("watcher", "unblocked: pr pulp/hosted-agents#9 merged", GROC, at=NOW - 400), content="unblocked: pr x/y#1")
        self.assertEqual(wakes([block, fake, forged])["grocery"], [])

    def test_a_check_that_holds_wakes_the_owner_once_per_verified(self):
        lines = dict(LINES)
        lines[GROC] = dict(line("grocery"), check="pr pulp/hosted-agents#537 merged")
        ver = post("watcher", "verified", GROC, at=NOW - 200)
        note = post("watcher", "checked: pr pulp/hosted-agents#537 merged holds (merged)", GROC, at=NOW - 199)
        got = wakes([ver, note], lines=lines)["grocery"]
        self.assertEqual(got, [{"id": ver["id"], "kind": "check", "thread": GROC, "channel": CH,
                                "ref": "pr pulp/hosted-agents#537 merged"}])
        # A verified on a line with no check wakes no one (only a check's verified is the watcher's to post).
        self.assertEqual(wakes([ver, note])["grocery"], [])

    def test_the_cos_gets_its_own_file_and_the_agents_theirs(self):
        block = post("cos-rh", "blocked: decision gm-certs", T["cos-rh"], at=NOW - 500)
        unb = post("watcher", "unblocked: decision gm-certs closed", T["cos-rh"], at=NOW - 400)
        got = wakes([block, unb], owner="cos-rh")
        cos = w.wakes_data(got, cos=True)
        agents = w.wakes_data(got, cos=False)
        self.assertEqual(sorted(cos), ["cos-rh.json"])
        self.assertEqual(sorted(agents), ["grocery.json", "todo.json"])
        self.assertEqual(json.loads(cos["cos-rh.json"])["wakes"][0]["id"], unb["id"])
        self.assertEqual(json.loads(agents["todo.json"]), {"owner": "todo", "wakes": []})

class Send(unittest.TestCase):
    def test_a_refused_mention_is_posted_again_without_it(self):
        calls = []

        def fake(*args):
            calls.append(args)
            if len(args) > 1 and args[-2] == "--mention":
                raise RuntimeError("buzz messages send: exit 1: not a member")
            return {}
        old = w.buzz
        try:
            w.buzz = fake
            w.send(["messages", "send", "--channel", CH, "--content", "x", "--mention", PK["grocery"]], PK["grocery"])
            with self.assertRaises(RuntimeError):
                w.send(["messages", "send", "--mention", PK["grocery"]], None)
        finally:
            w.buzz = old
        self.assertEqual(calls[1], ("messages", "send", "--channel", CH, "--content", "x"))
        self.assertEqual(len(calls), 3)
        calls.clear()
        w.buzz = fake
        try:
            w.send(["messages", "send", "--content", "--mention", "--mention", PK["grocery"]], PK["grocery"])
        finally:
            w.buzz = old
        self.assertEqual(calls[1], ("messages", "send", "--content", "--mention"))
