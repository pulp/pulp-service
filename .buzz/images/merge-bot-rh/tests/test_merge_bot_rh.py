"""Tests for merge-bot-rh. Run: python3 -m unittest discover -s .buzz/images/merge-bot-rh/tests

Signed test events are made here with throwaway keys (BIP340 signing below), never with a real key; the verifier is
also checked against the official BIP340 test vectors (fixtures/bip340-test-vectors.csv, from bitcoin/bips).
The GitHub layer is tested against recorded response shapes in fixtures/, with urllib stubbed out."""
import csv
import hashlib
import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import merge_bot_rh as m  # noqa: E402

REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
CH = "ab32a1ee-7b21-4187-a556-de579d1c6a7a"
SHA = "a" * 40


def repo_file(path):
    with open(os.path.join(REPO_ROOT, path)) as f:
        return f.read()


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

# The real org chart's shape with throwaway keys, and the real roster's login roles.
ORG = m.with_login_roles(m.load_org(f"""
roles:
  brian: {{pubkey: {PK['brian']}, github: [bmbouter]}}
  dkliban: {{pubkey: {PK['dkliban']}, github: [dkliban]}}
  ddebrito: {{pubkey: {PK['ddebrito']}, github: [decko]}}
  brians-claude: {{pubkey: {PK['brians-claude']}, reports_to: [brian, dkliban, ddebrito]}}
  cos-rh: {{pubkey: {PK['cos-rh']}, github: [hosted-pulp-bot], reports_to: brian}}
  pulpbot: {{reports_to: cos-rh}}
"""), m.yaml.safe_load(repo_file(".buzz/config/merge-bot/roster.yaml"))["login_roles"])
TYPES = m.load_types(repo_file(".buzz/config/merge-bot/change-types.yaml"))


def review(role, number=7, sha=SHA, channel=CH, at=1_700_000_000, kind=9):
    return sign({"pubkey": PK[role], "created_at": at, "kind": kind, "tags": [["h", channel]],
                 "content": f"review: pulp/hosted-agents#{number} {sha} approve"}, KEYS[role])


def pr(author="hosted-pulp-bot", **kw):
    return {"number": 7, "author": author, "head": SHA, "draft": False, "base": "main", **kw}


def files(*paths):
    return [{"path": p, "mode": "100644", "old_mode": "100644", "status": "modified"} for p in paths]


def decide(p, fs, events, now=1_700_000_100):
    reviews = m.counted_reviews(events, "pulp/hosted-agents", p["number"], p["head"], ORG, [CH], now=now)
    return m.decide(p, fs, TYPES, ORG, reviews)


def merges(p, fs, *roles):
    return decide(p, fs, [review(r) for r in roles])["merge"]


class Signatures(unittest.TestCase):
    def test_official_bip340_vectors(self):
        rows = list(csv.DictReader(io.StringIO(repo_file(".buzz/images/merge-bot-rh/tests/fixtures/bip340-test-vectors.csv"))))
        checked = 0
        for r in rows:
            msg = bytes.fromhex(r["message"])
            if len(msg) != 32:
                continue  # Nostr ids are always 32 bytes; the verifier refuses any other length
            try:
                pk, sig = bytes.fromhex(r["public key"]), bytes.fromhex(r["signature"])
            except ValueError:
                continue
            self.assertEqual(m.schnorr_verify(msg, pk, sig), r["verification result"] == "TRUE", r["index"])
            checked += 1
        self.assertGreaterEqual(checked, 14)

    def test_a_signed_review_verifies_and_a_changed_one_does_not(self):
        ev = review("brian")
        self.assertTrue(m.verify_event(ev))
        self.assertFalse(m.verify_event(dict(ev, content=ev["content"].replace("#7", "#8"))))


class Reviews(unittest.TestCase):
    def test_only_matching_verified_lines_in_the_channel_count(self):
        evs = [review("brian"), review("dkliban", sha="b" * 40), review("ddebrito", channel="other"),
               review("stranger"), review("brians-claude", kind=1), review("cos-rh", at=1_800_000_000)]
        got = m.counted_reviews(evs, "pulp/hosted-agents", 7, SHA, ORG, [CH], now=1_700_000_100)
        self.assertEqual([r["role"] for r in got], ["brian"])

    def test_one_count_per_key(self):
        got = m.counted_reviews([review("brian"), review("brian", at=1_700_000_001)], "pulp/hosted-agents", 7, SHA,
                                ORG, [CH], now=1_700_000_100)
        self.assertEqual(len(got), 1)


class LoginRoles(unittest.TestCase):
    def test_the_shared_login_is_cos_rh_and_bmbouter_is_brians_claude(self):
        self.assertEqual(ORG["logins"]["hosted-pulp-bot"], "cos-rh")
        self.assertEqual(ORG["logins"]["bmbouter"], "brians-claude")


class Decide(unittest.TestCase):
    def test_nothing_from_the_shared_login_merges_alone(self):
        charter = files(".buzz/agents/pulpbot/charter.md")
        self.assertFalse(merges(pr(), charter))
        self.assertFalse(merges(pr(), charter, "cos-rh"))  # cos-rh's own line cannot approve its shared login
        self.assertFalse(merges(pr(), charter, "brians-claude"))  # signer of record, in no approver list (541a7c50)
        self.assertTrue(merges(pr(), charter, "dkliban"))

    def test_brians_claudes_edits_need_a_person_line_even_for_definitions(self):
        charter = files(".buzz/agents/pulpbot/charter.md")
        self.assertFalse(merges(pr(author="bmbouter"), charter))  # brians-claude left author_alone (541a7c50)
        self.assertTrue(merges(pr(author="bmbouter"), charter, "brian"))
        trust = files(".buzz/agents/pulpbot/agent.yaml")
        self.assertFalse(merges(pr(author="bmbouter"), trust, "brians-claude"))
        self.assertFalse(merges(pr(author="bmbouter"), trust, "cos-rh"))  # not an approver
        for person in ("brian", "dkliban", "ddebrito"):
            self.assertTrue(merges(pr(author="bmbouter"), trust, person), person)

    def test_a_stranger_needs_a_line(self):
        d = decide(pr(author="someone"), files(".buzz/agents/pulpbot/charter.md"), [])
        self.assertFalse(d["merge"])
        self.assertIn("needs a review line", d["why"][0])

    def test_only_cos_rh_authors_enforcement_and_only_people_approve_it(self):
        for path in (".buzz/config/org-chart.yaml", ".buzz/config/merge-bot/change-types.yaml",
                     ".buzz/images/merge-bot-rh/merge_bot_rh.py", ".github/workflows/build-buzz-merge-bot-rh.yml",
                     ".github/workflows/test-buzz-merge-bot-rh.yml",
                     "deploy/buzz-agents/merge-bot-rh-deployment.yaml", ".buzz/agents/auditor-rh/charter.md",
                     ".buzz/images/buzz-agent-auditor-rh/Containerfile", "deploy/buzz-agents/auditor-rh-deployment.yaml"):
            self.assertEqual(m.type_of(path, TYPES)["name"], "enforcement", path)
        fs = files(".buzz/config/org-chart.yaml")
        self.assertTrue(merges(pr(), fs, "brian"))  # the shared login counts as cos-rh, which authors enforcement
        self.assertFalse(merges(pr(author="decko"), fs, "brian"))  # a person's own login does not author it
        self.assertFalse(merges(pr(author="someone"), fs, "brian"))
        self.assertFalse(merges(pr(author="bmbouter"), fs, "brians-claude"))
        self.assertFalse(merges(pr(author="bmbouter"), fs, "ddebrito"))  # brians-claude no longer authors it
        d = decide(pr(author="bmbouter"), fs, [review("brian")])
        self.assertIn("only cos-rh may author", d["why"][0])

    def test_every_type_must_be_satisfied(self):
        fs = files(".buzz/agents/pulpbot/charter.md", ".buzz/images/buzz-agent-pulpbot/Containerfile")
        self.assertFalse(merges(pr(author="bmbouter"), fs))
        self.assertTrue(merges(pr(author="bmbouter"), fs, "brian"))

    def test_forbidden_shapes(self):
        sym = [{"path": ".buzz/agents/x/charter.md", "mode": "120000", "old_mode": "100644", "status": "modified"}]
        self.assertFalse(decide(pr(author="bmbouter"), sym, [review("brian")])["merge"])
        gone = [{"path": ".buzz/config/merge-bot/roster.yaml", "mode": "000000", "old_mode": "100644", "status": "removed"}]
        self.assertFalse(decide(pr(author="bmbouter"), gone, [review("brian")])["merge"])

    def test_other_bases_are_left(self):
        self.assertFalse(decide(pr(base="stable"), files(".buzz/agents/x/charter.md"), [])["merge"])

    def test_buzz_paths(self):
        for p in (".buzz/x", "deploy/buzz-agents/a.yaml", "deploy/buzz-agents.yaml", ".github/workflows/build-buzz-x.yml"):
            self.assertTrue(m.on_buzz_path(p), p)
        for p in ("pulp_service/app/models.py", ".github/workflows/ci.yml", "deploy/clowdapp.yaml"):
            self.assertFalse(m.on_buzz_path(p), p)

    def test_every_merge_carries_the_trailer_and_its_review_ids(self):
        d = decide(pr(author="bmbouter"), files(".buzz/agents/pulpbot/agent.yaml"), [review("dkliban")])
        msg = m.merge_message(pr(author="bmbouter"), d)
        self.assertIn("\nMerged-by: merge-bot-rh\n", msg)
        self.assertIn(f"Review-events: {d['reviews'][0]['id']}", msg)
        alone = m.merge_message(pr(), {"types": ["definition"], "reviews": []})
        self.assertTrue(alone.endswith("Merged-by: merge-bot-rh\nReview-events: none"))


class Deployment(unittest.TestCase):
    def test_a_running_deployment_pins_the_image_by_digest(self):
        doc = m.yaml.safe_load(repo_file("deploy/buzz-agents/merge-bot-rh-deployment.yaml"))
        image = doc["spec"]["template"]["spec"]["containers"][0]["image"]
        if doc["spec"]["replicas"]:
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}\Z")
        self.assertRegex(image, r"\Aghcr\.io/pulp/merge-bot-rh@sha256:[0-9a-f]{64}\Z")  # pinned from v0.1.0 on


class RawDiff(unittest.TestCase):
    def test_parse_raw(self):
        text = ("\0".join([":100644 100644 " + "1" * 40 + " " + "2" * 40 + " M", ".buzz/a.md",
                           ":000000 120000 " + "0" * 40 + " " + "3" * 40 + " A", ".buzz/link",
                           ":100644 100644 " + "4" * 40 + " " + "4" * 40 + " R100", ".buzz/old", ".buzz/new"]) + "\0")
        got = m.parse_raw(text)
        self.assertEqual([(f["path"], f["status"], f["mode"]) for f in got],
                         [(".buzz/a.md", "modified", "100644"), (".buzz/link", "added", "120000"), (".buzz/new", "renamed", "100644")])
        self.assertEqual(got[2]["old_path"], ".buzz/old")


class StateClone(unittest.TestCase):
    """The state clone heals itself: a git failure is logged with its stderr (never the token), the clone is wiped and
    made again, and the read is tried once more, only once."""
    TOKEN = "ghp_" + "S3cretTokenValue" * 2
    PR = {"number": 7, "head": SHA}

    def setUp(self):
        import tempfile
        self.work = os.path.join(tempfile.mkdtemp(), "clone")
        self.logged, self.cmds, self.envs, self.fail_fetches, self.hang_fetches = [], [], [], 0, 0
        self.stderr = None
        self.killed = []
        for x in [mock.patch.object(m, "WORK", self.work), mock.patch.object(m, "token", return_value=self.TOKEN),
                  mock.patch.object(m, "log", side_effect=lambda *a: self.logged.append(" ".join(map(str, a)))),
                  mock.patch.object(m.subprocess, "Popen", side_effect=self.popen),
                  mock.patch.object(m.os, "killpg", side_effect=lambda pid, sig: self.killed.append((pid, sig)))]:
            x.start()
            self.addCleanup(x.stop)

    def popen(self, cmd, **kw):
        test = self
        self.cmds.append(cmd)
        self.envs.append(kw.get("env") or {})
        self.assertTrue(kw.get("start_new_session"), "git must run in its own process group")

        class P:
            pid = 4242
            returncode = 0

            def communicate(p, timeout=None):
                if p.done is not None:
                    return p.done
                if cmd[1] == "init":
                    os.makedirs(os.path.join(test.work, "objects"))
                elif "fetch" in cmd and test.hang_fetches:
                    test.hang_fetches -= 1
                    p.done = ("", "")
                    raise m.subprocess.TimeoutExpired(cmd, timeout)
                elif "fetch" in cmd and test.fail_fetches:
                    test.fail_fetches -= 1
                    p.returncode = 128
                    return "", test.stderr or (
                        "fatal: Unable to create '%s/shallow.lock': File exists. remote https://x-access-token:%s@"
                        "github.com/x said Authorization: Bearer %s" % (test.work, test.TOKEN, test.TOKEN))
                out = {"rev-parse": SHA + "\n", "merge-base": "b" * 40 + "\n",
                       "diff": ":100644 100644 " + "1" * 40 + " " + "2" * 40 + " M\0.buzz/a.md\0"}
                return next((v for k, v in out.items() if k in cmd), ""), ""
        p = P()
        p.done = None
        return p

    def read(self):
        return m.changed_files(self.PR)

    def fetches(self):
        return [c for c in self.cmds if "fetch" in c]

    def test_a_healthy_clone_reads_once_and_keeps_the_token_out_of_urls_and_arguments(self):
        self.assertEqual([f["path"] for f in self.read()], [".buzz/a.md"])
        self.assertEqual(len(self.fetches()), 1)
        self.assertNotIn(self.TOKEN, " ".join(" ".join(c) for c in self.cmds))
        self.assertIn("https://github.com/pulp/hosted-agents.git", self.fetches()[0])
        env = self.envs[-1]
        conf = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertTrue(conf["http.https://github.com/.extraheader"].startswith("Authorization: Basic "))
        self.assertIn("http.lowSpeedLimit", conf)
        self.assertIn("http.lowSpeedTime", conf)
        self.assertEqual(self.logged, [])

    def test_a_failed_read_wipes_the_clone_and_retries_once(self):
        os.makedirs(os.path.join(self.work, "objects"))
        stale = os.path.join(self.work, "shallow.lock")
        open(stale, "w").close()
        self.fail_fetches = 1
        self.assertEqual([f["path"] for f in self.read()], [".buzz/a.md"])
        self.assertFalse(os.path.exists(stale), "the clone was not wiped")
        self.assertEqual(len(self.fetches()), 2)
        self.assertEqual(sum(1 for c in self.cmds if c[1] == "init"), 1, "the clone was not made again")
        self.assertEqual(len(self.logged), 1)
        self.assertIn("shallow.lock': File exists", self.logged[0])
        self.assertIn("git -C", self.logged[0])
        self.assertIn("wiping", self.logged[0])

    def test_a_second_failure_goes_to_the_next_pass_without_a_third_try(self):
        self.fail_fetches = 5
        with self.assertRaises(m.GitFailed) as e:
            self.read()
        self.assertEqual(len(self.fetches()), 2)
        self.assertEqual(self.fail_fetches, 3)
        self.assertIn("File exists", str(e.exception))
        self.assertNotIn(self.TOKEN, str(e.exception))

    def test_the_token_never_reaches_the_log(self):
        self.fail_fetches = 2
        out = io.StringIO()
        pr = dict(self.PR, author="bmbouter", base="main", head_repo="pulp/hosted-agents", draft=False)
        with mock.patch.object(m, "api_paths", return_value=[".buzz/a.md"]), mock.patch("sys.stdout", out):
            self.assertIsNone(m.decide_one(pr, ORG, [CH], {}, None, True, None))
        text = "\n".join(self.logged) + out.getvalue()
        self.assertEqual(len(self.logged), 2)
        self.assertIn("could not read its files (GitFailed", self.logged[1])
        self.assertIn("File exists", self.logged[1])
        self.assertNotIn(self.TOKEN, text)
        self.assertNotIn(m.base64.b64encode(f"x-access-token:{self.TOKEN}".encode()).decode(), text)
        self.assertIn("https://***@github.com", text)

    def test_a_token_at_the_truncation_cut_is_masked(self):
        basic = m.base64.b64encode(f"x-access-token:{self.TOKEN}".encode()).decode()
        for secret in (self.TOKEN, basic):
            for shift in range(1, len(secret)):
                # The cut keeps the last GIT_STDERR_MAX characters; place the secret so it straddles that cut.
                tail = "x" * (m.GIT_STDERR_MAX - shift)
                self.stderr, self.fail_fetches, self.cmds = "fatal: " + secret + tail, 1, []
                os.makedirs(os.path.join(self.work, "objects"), exist_ok=True)
                with self.assertRaises(m.GitFailed) as e:
                    m.run_git("fetch", "x")
                msg = str(e.exception)
                for k in range(8, len(secret) + 1):
                    self.assertNotIn(secret[-k:], msg, f"a {k} character suffix leaked at shift {shift}")

    def test_a_hung_git_is_killed_by_group_and_left_for_the_next_pass_without_a_wipe(self):
        os.makedirs(os.path.join(self.work, "objects"))
        keep = os.path.join(self.work, "objects", "pack-keep")
        open(keep, "w").close()
        self.hang_fetches = 3
        with self.assertRaises(m.GitTimedOut) as e:
            self.read()
        self.assertIn("timed out", str(e.exception))
        self.assertEqual(len(self.fetches()), 1, "a timeout must not be retried in the same pass")
        self.assertEqual(self.killed, [(4242, m.signal.SIGKILL)])
        self.assertTrue(os.path.exists(keep), "a timeout must not wipe the clone")
        self.assertEqual(self.logged, [])

    def test_a_timeout_is_logged_once_by_the_caller(self):
        self.hang_fetches = 1
        pr = dict(self.PR, author="bmbouter", base="main", head_repo="pulp/hosted-agents", draft=False)
        with mock.patch.object(m, "api_paths", return_value=[".buzz/a.md"]):
            self.assertIsNone(m.decide_one(pr, ORG, [CH], {}, None, True, None))
        self.assertEqual(len(self.logged), 1)
        self.assertIn("could not read its files (GitTimedOut", self.logged[0])
        self.assertNotIn("wiping", self.logged[0])

    def test_gc_never_runs_detached(self):
        env = m.git_env("t")
        conf = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        self.assertEqual(conf["gc.autoDetach"], "false")
        self.assertEqual(conf["maintenance.autoDetach"], "false")

    def test_redact(self):
        b = m.base64.b64encode(b"x-access-token:tok123").decode()
        self.assertEqual(m.redact(f"tok123 https://u:p@github.com Authorization: Basic {b}", "tok123"),
                         "*** https://***@github.com Authorization: Basic ***")


class PassSummary(unittest.TestCase):
    """A quiet bot says it is alive: one line when a pass differs from the last, else one every HEARTBEAT_S."""

    def setUp(self):
        self.logged = []
        for x in [mock.patch.object(m, "log", side_effect=lambda *a: self.logged.append(" ".join(map(str, a)))),
                  mock.patch.dict(m._last, {"summary": None, "at": 0.0})]:
            x.start()
            self.addCleanup(x.stop)
        m._tally.clear()
        self.addCleanup(m._tally.clear)

    def test_same_pass_logs_once_then_on_change_and_on_heartbeat(self):
        for _ in range(6):
            m.count("mine")
            m.count("waiting")
        m.pass_summary(40, 3.2, now=1000)
        m.pass_summary(40, 3.1, now=1070)
        self.assertEqual(len(self.logged), 1)
        self.assertIn("pass: 40 open, mine 6, waiting 6, merged 0, refused 0, unread 0, errors 0", self.logged[0])
        m.count("merged")
        m.pass_summary(40, 3.0, now=1140)
        self.assertEqual(len(self.logged), 2)
        m.pass_summary(40, 3.0, now=1140 + m.HEARTBEAT_S)
        self.assertEqual(len(self.logged), 3)

    def test_a_pass_counts_what_it_did(self):
        def one(pr, *a):
            m.count("mine")
            m.count("waiting" if pr["number"] % 2 else "merged")
        with mock.patch.object(m, "raw_file", side_effect=lambda p: repo_file(p)), \
             mock.patch.object(m, "open_prs", return_value=[{"number": n, "head_repo": m.REPO, "draft": False}
                                                            for n in (1, 2, 3)]), \
             mock.patch.object(m, "decide_one", side_effect=one):
            m.one_pass()
        self.assertEqual(len(self.logged), 1)
        self.assertIn("pass: 3 open, mine 3, waiting 2, merged 1,", self.logged[0])


class _Resp:
    def __init__(self, data, headers=None):
        self.data, self.headers = data, headers or {}

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class GitHubLayer(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.pulls = repo_file(".buzz/images/merge-bot-rh/tests/fixtures/pulls.json").encode()
        p = [mock.patch.object(m, "token", return_value="t"), mock.patch.object(m.time, "sleep", lambda s: None)]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def fake(self, req, timeout=None):
        self.calls.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None))
        if "/pulls?" in req.full_url:
            return _Resp(self.pulls)
        if "/comments?" in req.full_url:
            return _Resp(b"[]")
        return _Resp(b'{"merged": true}')

    def test_open_prs_reads_the_fields_the_bot_uses(self):
        with mock.patch("urllib.request.urlopen", self.fake):
            got = m.open_prs()
        self.assertEqual([(p["number"], p["author"], p["head_repo"], p["draft"]) for p in got],
                         [(1749, "hosted-pulp-bot", "pulp/hosted-agents", False), (1750, "dkliban", "dkliban/hosted-agents", True)])
        self.assertIn("state=open&base=main", self.calls[0][1])

    def test_merge_pins_the_head_and_squashes(self):
        with mock.patch("urllib.request.urlopen", self.fake):
            m.merge(pr(), {"types": ["definition"], "reviews": []})
        method, url, body = self.calls[0]
        self.assertEqual((method, url.endswith("/repos/pulp/hosted-agents/pulls/7/merge")), ("PUT", True))
        self.assertEqual((body["sha"], body["merge_method"]), (SHA, "squash"))
        self.assertTrue(body["commit_title"].startswith("merge-bot-rh merged #7"))
        self.assertIn("Merged-by: merge-bot-rh", body["commit_message"])

    def test_comments_are_paged_and_posted_once_per_decision(self):
        body = f"{m.MARK}\nmerge-bot-rh, head {SHA[:12]}: not merged: x"
        pages = {1: [{"body": "other"}] * 100, 2: [{"body": body}]}

        def paged(req, timeout=None):
            self.calls.append(req.get_method())
            page = int(req.full_url.rsplit("page=", 1)[1])
            return _Resp(json.dumps(pages.get(page, [])).encode())
        with mock.patch("urllib.request.urlopen", paged):
            m.comment_once(7, SHA, "not merged: x")
        self.assertEqual(self.calls, ["GET", "GET"])  # found on page 2, no new post

    def test_a_rate_limit_is_waited_out_then_retried(self):
        n = {"i": 0}

        def limited(req, timeout=None):
            n["i"] += 1
            if n["i"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "slow down", {"Retry-After": "2"}, None)
            return _Resp(b"[]")
        with mock.patch("urllib.request.urlopen", limited):
            self.assertEqual(m.github("GET", "/x"), [])
        self.assertEqual(n["i"], 2)

    def test_a_permission_refusal_is_not_retried(self):
        def refused(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 403, "no", {"X-RateLimit-Remaining": "4000"}, None)
        with mock.patch("urllib.request.urlopen", refused):
            with self.assertRaises(urllib.error.HTTPError):
                m.github("GET", "/x")

    def test_forks_and_drafts_are_not_considered(self):
        seen = []
        with mock.patch("urllib.request.urlopen", self.fake), \
             mock.patch.object(m, "raw_file", side_effect=lambda p: repo_file(p)), \
             mock.patch.object(m, "decide_one", side_effect=lambda pr, *a: seen.append(pr["number"])):
            m.one_pass()
        self.assertEqual(seen, [1749])  # 1750 is a draft from a fork


class RepoConfig(unittest.TestCase):
    def test_the_real_roster_names_rh_staff_as_the_review_channel(self):
        roster = m.yaml.safe_load(repo_file(".buzz/config/merge-bot/roster.yaml"))
        self.assertTrue(roster.get("review_channels"))
        self.assertIn(CH, roster["review_channels"])
        self.assertEqual(roster["login_roles"], {"bmbouter": "brians-claude"})

    def test_the_real_org_chart_loads(self):
        org = m.load_org(repo_file(".buzz/config/org-chart.yaml"))
        self.assertEqual(m.above(org, "cos-rh"), {"brian"})


if __name__ == "__main__":
    unittest.main()
