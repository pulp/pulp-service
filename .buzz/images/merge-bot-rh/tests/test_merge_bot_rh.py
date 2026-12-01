"""Tests for merge-bot-rh. Run: python3 -m unittest discover -s .buzz/images/merge-bot-rh/tests

Signed test events are made here with throwaway keys (BIP340 signing below), never with a real key.
The GitHub layer is tested against recorded response shapes in fixtures/, with urllib stubbed out."""
import hashlib
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import merge_bot_rh as m  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
CH = "ab32a1ee-7b21-4187-a556-de579d1c6a7a"
SHA = "a" * 40


def pub(sk):
    return m._mul(m._G, sk)[0].to_bytes(32, "big").hex()


def sign(ev, sk):
    """BIP340 sign, for tests only."""
    ev = dict(ev)
    ev["id"] = m.event_id(ev)
    msg = bytes.fromhex(ev["id"])
    p = m._mul(m._G, sk)
    d = sk if p[1] % 2 == 0 else m._N - sk
    px = p[0].to_bytes(32, "big")
    aux = hashlib.sha256(b"test" + msg).digest()
    t = (d ^ int.from_bytes(m._tagged("BIP0340/aux", aux), "big")).to_bytes(32, "big")
    k0 = int.from_bytes(m._tagged("BIP0340/nonce", t + px + msg), "big") % m._N
    r = m._mul(m._G, k0)
    k = k0 if r[1] % 2 == 0 else m._N - k0
    rx = r[0].to_bytes(32, "big")
    e = int.from_bytes(m._tagged("BIP0340/challenge", rx + px + msg), "big") % m._N
    ev["sig"] = (rx + ((k + e * d) % m._N).to_bytes(32, "big")).hex()
    return ev


KEYS = {"brian": 11, "dkliban": 12, "ddebrito": 13, "brians-claude": 14, "cos-rh": 15, "stranger": 16}
PK = {r: pub(k) for r, k in KEYS.items()}

ORG = m.load_org(f"""
roles:
  brian: {{pubkey: {PK['brian']}, github: [bmbouter]}}
  dkliban: {{pubkey: {PK['dkliban']}, github: [dkliban]}}
  ddebrito: {{pubkey: {PK['ddebrito']}, github: [decko]}}
  brians-claude: {{pubkey: {PK['brians-claude']}, reports_to: [brian, dkliban, ddebrito]}}
  cos-rh: {{pubkey: {PK['cos-rh']}, github: [hosted-pulp-bot], reports_to: brians-claude}}
  pulpbot: {{reports_to: cos-rh}}
""")
with open(os.path.join(REPO_ROOT, ".buzz/config/merge-bot/change-types.yaml")) as f:
    TYPES = m.load_types(f.read())


def review(role, number=7, sha=SHA, channel=CH, at=1_700_000_000, kind=9):
    return sign({"pubkey": PK[role], "created_at": at, "kind": kind, "tags": [["h", channel]],
                 "content": f"review: pulp/pulp-service#{number} {sha} approve"}, KEYS[role])


def pr(author="hosted-pulp-bot", **kw):
    return {"number": 7, "author": author, "head": SHA, "draft": False, "base": "main", **kw}


def files(*paths):
    return [{"path": p, "mode": "100644", "old_mode": "100644", "status": "modified"} for p in paths]


def decide(p, fs, events, now=1_700_000_100):
    reviews = m.counted_reviews(events, "pulp/pulp-service", p["number"], p["head"], ORG, [CH], now=now)
    return m.decide(p, fs, TYPES, ORG, reviews)


class Signatures(unittest.TestCase):
    def test_a_signed_review_verifies_and_a_changed_one_does_not(self):
        ev = review("brian")
        self.assertTrue(m.verify_event(ev))
        bad = dict(ev, content=ev["content"].replace("#7", "#8"))
        self.assertFalse(m.verify_event(bad))


class Reviews(unittest.TestCase):
    def test_only_matching_verified_lines_in_the_channel_count(self):
        evs = [review("brian"), review("dkliban", sha="b" * 40), review("ddebrito", channel="other"),
               review("stranger"), review("brians-claude", kind=1), review("cos-rh", at=1_800_000_000)]
        got = m.counted_reviews(evs, "pulp/pulp-service", 7, SHA, ORG, [CH], now=1_700_000_100)
        self.assertEqual([r["role"] for r in got], ["brian"])

    def test_one_count_per_key(self):
        got = m.counted_reviews([review("brian"), review("brian", at=1_700_000_001)], "pulp/pulp-service", 7, SHA,
                                ORG, [CH], now=1_700_000_100)
        self.assertEqual(len(got), 1)


class Decide(unittest.TestCase):
    def test_cos_rh_charter_edit_merges_alone(self):
        d = decide(pr(), files(".buzz/agents/pulpbot/charter.md", ".buzz/agents/cos-rh/skills/x/SKILL.md"), [])
        self.assertTrue(d["merge"], d["why"])
        self.assertEqual(m.merge_message(pr(), d).splitlines()[-1], "Reviews: none required")

    def test_a_stranger_charter_edit_needs_a_line(self):
        d = decide(pr(author="someone"), files(".buzz/agents/pulpbot/charter.md"), [])
        self.assertFalse(d["merge"])
        self.assertIn("needs a review line", d["why"][0])

    def test_trust_needs_an_approver_line(self):
        fs = files(".buzz/agents/pulpbot/agent.yaml")
        self.assertFalse(decide(pr(), fs, [])["merge"])
        self.assertFalse(decide(pr(), fs, [review("cos-rh")])["merge"])  # the author's own role never approves
        d = decide(pr(), fs, [review("dkliban")])
        self.assertTrue(d["merge"], d["why"])
        self.assertIn("dkliban", m.merge_message(pr(), d))

    def test_a_role_below_the_author_does_not_approve(self):
        fs = files("deploy/buzz-agents/pulpbot-deployment.yaml")
        self.assertFalse(decide(pr(author="decko"), fs, [review("brians-claude")])["merge"])
        self.assertTrue(decide(pr(author="decko"), fs, [review("dkliban")])["merge"])

    def test_bmbouter_pull_requests_are_brians_claudes(self):
        global ORG
        saved = ORG
        with open(os.path.join(REPO_ROOT, ".buzz/config/merge-bot/roster.yaml")) as f:
            ORG = m.with_login_roles(saved, m.yaml.safe_load(f.read()).get("login_roles"))
        try:
            fs = files(".buzz/agents/pulpbot/agent.yaml")
            self.assertFalse(decide(pr(author="bmbouter"), fs, [review("brians-claude")])["merge"])  # never its own
            for role in ("brian", "dkliban", "ddebrito"):
                self.assertTrue(decide(pr(author="bmbouter"), fs, [review(role)])["merge"], role)
            self.assertFalse(decide(pr(author="bmbouter"), fs, [review("cos-rh")])["merge"])  # below the author
            self.assertTrue(decide(pr(author="bmbouter"), files(".buzz/agents/pulpbot/charter.md"), [])["merge"])
            self.assertEqual(ORG["logins"]["hosted-pulp-bot"], "cos-rh")
        finally:
            ORG = saved

    def test_every_type_must_be_satisfied(self):
        fs = files(".buzz/agents/pulpbot/charter.md", ".buzz/images/buzz-agent-pulpbot/Containerfile")
        self.assertFalse(decide(pr(), fs, [])["merge"])
        self.assertTrue(decide(pr(), fs, [review("brian")])["merge"])

    def test_the_bot_and_its_config_are_enforcement(self):
        for path in (".buzz/config/org-chart.yaml", ".buzz/images/merge-bot-rh/merge_bot_rh.py",
                     ".github/workflows/build-buzz-merge-bot-rh.yml"):
            self.assertEqual(m.type_of(path, TYPES)["name"], "enforcement", path)

    def test_forbidden_shapes(self):
        sym = [{"path": ".buzz/agents/x/charter.md", "mode": "120000", "old_mode": "100644", "status": "modified"}]
        self.assertFalse(decide(pr(), sym, [review("brian")])["merge"])
        gone = [{"path": ".buzz/config/merge-bot/roster.yaml", "mode": "000000", "old_mode": "100644", "status": "removed"}]
        self.assertFalse(decide(pr(), gone, [review("brian")])["merge"])

    def test_drafts_and_other_bases_are_left(self):
        self.assertFalse(decide(pr(draft=True), files(".buzz/agents/x/charter.md"), [])["merge"])
        self.assertFalse(decide(pr(base="stable"), files(".buzz/agents/x/charter.md"), [])["merge"])

    def test_buzz_paths(self):
        for p in (".buzz/x", "deploy/buzz-agents/a.yaml", "deploy/buzz-agents.yaml", ".github/workflows/build-buzz-x.yml"):
            self.assertTrue(m.on_buzz_path(p), p)
        for p in ("pulp_service/app/models.py", ".github/workflows/ci.yml", "deploy/clowdapp.yaml"):
            self.assertFalse(m.on_buzz_path(p), p)


class RawDiff(unittest.TestCase):
    def test_parse_raw(self):
        text = ("\0".join([":100644 100644 " + "1" * 40 + " " + "2" * 40 + " M", ".buzz/a.md",
                           ":000000 120000 " + "0" * 40 + " " + "3" * 40 + " A", ".buzz/link",
                           ":100644 100644 " + "4" * 40 + " " + "4" * 40 + " R100", ".buzz/old", ".buzz/new"]) + "\0")
        got = m.parse_raw(text)
        self.assertEqual([(f["path"], f["status"], f["mode"]) for f in got],
                         [(".buzz/a.md", "modified", "100644"), (".buzz/link", "added", "120000"), (".buzz/new", "renamed", "100644")])
        self.assertEqual(got[2]["old_path"], ".buzz/old")


class _Resp:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class GitHubLayer(unittest.TestCase):
    def setUp(self):
        self.calls = []
        with open(os.path.join(HERE, "fixtures", "pulls.json")) as f:
            self.pulls = f.read().encode()

    def fake(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None))
        if "/pulls?" in req.full_url:
            return _Resp(self.pulls)
        if req.full_url.endswith("/comments?per_page=100"):
            return _Resp(b"[]")
        return _Resp(b'{"merged": true}')

    def test_open_prs_reads_the_fields_the_bot_uses(self):
        with mock.patch.object(m, "token", return_value="t"), mock.patch("urllib.request.urlopen", self.fake):
            got = m.open_prs()
        self.assertEqual(got, [{"number": 1749, "author": "hosted-pulp-bot", "head": "c" * 40, "draft": False, "base": "main"},
                               {"number": 1750, "author": "dkliban", "head": "d" * 40, "draft": True, "base": "main"}])
        self.assertIn("state=open&base=main", self.calls[0][1])

    def test_merge_pins_the_head_and_squashes(self):
        p = pr()
        d = {"types": ["definition"], "reviews": []}
        with mock.patch.object(m, "token", return_value="t"), mock.patch("urllib.request.urlopen", self.fake):
            m.merge(p, d)
        method, url, body = self.calls[0]
        self.assertEqual((method, url.endswith("/repos/pulp/pulp-service/pulls/7/merge")), ("PUT", True))
        self.assertEqual((body["sha"], body["merge_method"]), (SHA, "squash"))
        self.assertTrue(body["commit_title"].startswith("merge-bot-rh merged #7"))

    def test_a_comment_is_posted_once_per_decision(self):
        with mock.patch.object(m, "token", return_value="t"), mock.patch("urllib.request.urlopen", self.fake):
            m.comment_once(7, SHA, "not merged: x")
        self.assertEqual([c[0] for c in self.calls], ["GET", "POST"])
        body = self.calls[1][2]["body"]
        self.calls.clear()

        def seen(req, timeout=None):
            self.calls.append(req.get_method())
            return _Resp(json.dumps([{"body": body}]).encode())
        with mock.patch.object(m, "token", return_value="t"), mock.patch("urllib.request.urlopen", seen):
            m.comment_once(7, SHA, "not merged: x")
        self.assertEqual(self.calls, ["GET"])


class RepoConfig(unittest.TestCase):
    def test_the_real_org_chart_loads(self):
        with open(os.path.join(REPO_ROOT, ".buzz/config/org-chart.yaml")) as f:
            org = m.load_org(f.read())
        self.assertEqual(org["logins"]["hosted-pulp-bot"], "cos-rh")
        self.assertEqual(m.above(org, "cos-rh"), {"brians-claude", "brian", "dkliban", "ddebrito"})


if __name__ == "__main__":
    unittest.main()
