"""approval-check's review line path (RH #audit 515a8a28): a squash commit counts when its body cites an approver's
review line for the PR and head it squashes, and the commit's tree is that head merged onto its parent.

Run: python3 -m unittest discover -s .buzz/images/buzz-agent-auditor-rh/tests"""
import contextlib
import importlib.machinery
import io
import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "approval-check"
BC = "b2c27984dfa4d40e8a221f76015b51202856735a3e65df03e374114419d2b4db"
COS = "6a14bf7b3d7259f77e5b40a4817a084b11002f54e585eda431c4befa5d150c0d"
OTHER = "1" * 64
EV = "e" * 64


def load(gm=True, approvers=BC, self_keys=BC):
    os.environ.update({"APPROVER_KEYS": approvers, "APPROVAL_CHANNELS": "c", "REVIEW_REPO": "pulp/hosted-agents",
                       "SELF_REVIEW_KEYS": self_keys, "SELF_REVIEW_LOGIN": "bmbouter"})
    if gm:
        os.environ["GM_KEY"] = COS
    else:
        os.environ.pop("GM_KEY", None)
    loader = importlib.machinery.SourceFileLoader("approval_check_rh", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.event_valid = lambda e: None
    return mod


def git(r, *args):
    return subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


class Repo(unittest.TestCase):
    """A scratch git repo with a main branch, and helpers for a PR head, its squash and a relay event."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.r = Path(self.tmp.name)
        git(self.r, "init", "-q", "-b", "main")
        (self.r / "a.txt").write_text("one\n")
        (self.r / "b.txt").write_text("b\n")
        git(self.r, "add", ".")
        git(self.r, "commit", "-q", "-m", "start")
        self.cwd = os.getcwd()
        os.chdir(self.r)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def pr_head(self, text="two\n"):
        """A PR branch off main with one commit; returns its head sha, main checked out again."""
        git(self.r, "checkout", "-q", "-b", "pr")
        (self.r / "a.txt").write_text(text)
        git(self.r, "commit", "-q", "-am", "pr change")
        head = git(self.r, "rev-parse", "HEAD")
        git(self.r, "checkout", "-q", "main")
        return head

    def squash(self, head, body, subject="change (#12)", extra=None):
        """Squash head onto main as GitHub does, optionally with an extra file change, and return the commit."""
        git(self.r, "merge", "-q", "--squash", head)
        if extra:
            (self.r / extra).write_text("sneaked\n")
            git(self.r, "add", extra)
        git(self.r, "commit", "-q", "-m", f"{subject}\n\n{body}")
        return git(self.r, "rev-parse", "HEAD")

    def event(self, ac, content, pubkey=BC, created_at=None, thread_keys=()):
        created_at = int(time.time()) - 60 if created_at is None else created_at
        ev = {"id": EV, "pubkey": pubkey, "created_at": created_at, "content": content}
        thread = [ev] + [{"id": str(i) * 64, "pubkey": k, "created_at": 0, "content": "x"} for i, k in enumerate(thread_keys)]
        ac.fetch_thread = lambda eid: (ev, thread) if eid == EV else (None, "not found in APPROVAL_CHANNELS")


class ReviewLine(Repo):
    def test_merge_bot_squash_on_a_review_line_is_ok(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Change types: staff\nReviews: brians-claude b2c27984 event {EV}\n\nMerged-by: merge-bot-rh\n"
                          f"Review-events: {EV}", subject="merge-bot-rh merged #12 at x (#12)")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(sha)[:2], ("OK", f"review {EV[:8]}"))

    def test_an_admin_merge_citing_its_review_line_is_ok_without_a_gm_thread(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(sha)[:2], ("OK", f"review {EV[:8]}"))

    def test_a_subject_without_a_pr_number_takes_the_reviews(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}", subject="pin the image")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(sha)[0], "OK")

    def test_a_direct_yes_in_a_cos_thread_still_counts(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, "yes", thread_keys=(COS,))
        self.assertEqual(ac.check_commit(sha)[:2], ("OK", f"yes {EV[:8]}"))

    def test_without_gm_key_a_direct_yes_counts_nowhere(self):
        ac = load(gm=False)
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, "yes", thread_keys=(COS,))
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("no GM_KEY set", why)

    def test_a_squash_with_more_than_the_reviewed_head_is_bad(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}", extra="b.txt")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("is not reviewed head", why)

    def test_a_review_of_another_head_is_bad(self):
        ac = load()
        head = self.pr_head()
        git(self.r, "checkout", "-q", "pr")
        (self.r / "a.txt").write_text("three\n")
        git(self.r, "commit", "-q", "-am", "pushed after the review")
        later = git(self.r, "rev-parse", "HEAD")
        git(self.r, "checkout", "-q", "main")
        sha = self.squash(later, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("is not reviewed head", why)

    def test_a_review_of_another_pr_or_repo_or_a_reject_is_bad(self):
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        for content, reason in ((f"review: pulp/hosted-agents#13 {head} approve", "a review of #13, not #12"),
                                (f"review: pulp/other#12 {head} approve", "not a review line"),
                                (f"review: pulp/hosted-agents#12 {head} reject", "not a review line")):
            ac = load()
            self.event(ac, content)
            status, why, _ = ac.check_commit(sha)
            self.assertEqual(status, "BAD", content)
            self.assertIn(reason, why, content)

    def test_a_review_by_a_non_approver_is_bad(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve", pubkey=OTHER)
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("not an approver", why)

    def test_a_review_after_the_commit_is_bad(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve", created_at=2 ** 40)
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("created after the commit", why)

    def test_a_merge_commit_is_not_a_squash(self):
        ac = load()
        head = self.pr_head()
        git(self.r, "merge", "-q", "--no-ff", "-m", f"change (#12)\n\nApproved by Brian's Claude {EV}", head)
        sha = git(self.r, "rev-parse", "HEAD")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertIn("more than one parent", ac.check_review_line(EV, sha, "12", int(time.time())))

    def test_a_short_approved_by_line_is_still_missing(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, "Approved-by: Brian's Claude (b2c27984), review of head 403aa27a")
        self.assertEqual(ac.check_commit(sha)[0], "MISSING")

    def test_a_replay_after_a_revert_is_bad(self):
        ac = load()
        head = self.pr_head()
        first = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(first)[0], "OK")
        git(self.r, "revert", "--no-edit", first)
        again = self.squash(head, f"Approved by Brian's Claude {EV}")
        status, why, _ = ac.check_commit(again)
        self.assertEqual(status, "BAD")
        self.assertIn(f"already used by {first[:7]}, a review line is single use", why)

    def test_a_merge_bot_replay_naming_the_event_in_its_trailer_is_bad(self):
        ac = load()
        head = self.pr_head()
        body = f"Reviews: brians-claude b2c27984 event {EV}\n\nMerged-by: merge-bot-rh\nReview-events: {EV}"
        first = self.squash(head, body, subject="merge-bot-rh merged #12 at x (#12)")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(first)[0], "OK")
        git(self.r, "revert", "--no-edit", first)
        again = self.squash(head, body, subject="merge-bot-rh merged #12 at x (#12)")
        self.assertEqual(ac.check_commit(again)[0], "BAD")

    def test_a_new_review_line_relands_after_a_revert(self):
        ac = load()
        head = self.pr_head()
        first = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve")
        self.assertEqual(ac.check_commit(first)[0], "OK")
        git(self.r, "revert", "--no-edit", first)
        fresh = "f" * 64
        again = self.squash(head, f"Approved by Brian's Claude {fresh}")
        ev = {"id": fresh, "pubkey": BC, "created_at": int(time.time()) - 60,
              "content": f"review: pulp/hosted-agents#12 {head} approve"}
        ac.fetch_thread = lambda eid: (ev, [ev]) if eid == fresh else (None, "not found")
        self.assertEqual(ac.check_commit(again)[:2], ("OK", f"review {fresh[:8]}"))

    def test_a_review_line_older_than_seven_days_is_bad(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#12 {head} approve", created_at=int(time.time()) - 8 * 86400)
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("older than 7 days at the commit", why)

    def test_a_review_line_is_not_a_direct_yes(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}")
        self.event(ac, f"review: pulp/hosted-agents#13 {head} approve", thread_keys=(COS,))
        self.assertIn("a review line, which counts only", ac.check_yes(EV, 2 ** 40))
        status, why, _ = ac.check_commit(sha)
        self.assertEqual(status, "BAD")
        self.assertIn("a review of #13, not #12", why)

    def test_soft_git_has_a_timeout_and_no_prompt(self):
        ac = load()
        seen = {}

        def run(cmd, **kw):
            seen.update(kw)
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        ac.subprocess.run, saved = run, ac.subprocess.run
        try:
            self.assertIsNone(ac.soft_git("fetch", "-q", "origin", "x"))
        finally:
            ac.subprocess.run = saved
        self.assertEqual(seen["timeout"], 60)
        self.assertEqual(seen["env"]["GIT_TERMINAL_PROMPT"], "0")


class SelfReview(Repo):
    """Brian's decision of 2026-12-03: a landing on an approval by Brian's Claude's RH key on a PR bmbouter authored
    is printed as a SELF-REVIEW record. The PR is bound to the commit through GitHub; the record is dropped only when
    that binding holds and the author is someone else, and listed fail closed otherwise."""

    def stub(self, ac, author="bmbouter", number=12, head=None, merged=True, fail=None):
        """GitHub's commits/<sha>/pulls answer: one PR merged as the commit, by author, with head (default: reviewed)."""
        self.asked = []

        def pulls(sha):
            self.asked.append(sha)
            if fail:
                return None, fail
            return [{"number": number, "user": {"login": author}, "merge_commit_sha": sha if merged else "0" * 40,
                     "head": {"sha": head or self.head}}], None
        ac.commit_pulls = pulls

    def landed(self, ac, subject="change (#12)", pubkey=BC, **github):
        self.head = self.pr_head()
        sha = self.squash(self.head, f"Approved by Brian's Claude {EV}", subject=subject)
        self.event(ac, f"review: pulp/hosted-agents#12 {self.head} approve", pubkey=pubkey)
        self.stub(ac, **github)
        status, _, subj = ac.check_commit(sha)
        self.assertEqual(status, "OK")
        return sha, ac.self_review(sha, subj, ac.LANDED[sha])

    def line(self, sha, pr="12", subject="change (#12)"):
        return f"SELF-REVIEW pulp/hosted-agents #{pr} {sha[:7]} review {EV}: {subject}"

    def test_own_pr_on_own_review_line_is_recorded(self):
        ac = load()
        sha, line = self.landed(ac)
        self.assertEqual(line, self.line(sha))
        self.assertEqual(self.asked, [sha])

    def test_a_bound_pr_of_someone_else_is_not_recorded(self):
        ac = load()
        self.assertIsNone(self.landed(ac, author="hosted-pulp-bot")[1])

    def test_another_approvers_review_is_not_recorded(self):
        ac = load(approvers=f"{BC},{OTHER}")
        self.assertIsNone(self.landed(ac, pubkey=OTHER)[1])
        self.assertEqual(self.asked, [])

    def test_an_unreadable_api_is_listed_fail_closed(self):
        ac = load()
        sha, line = self.landed(ac, fail="GitHub API: HTTPError")
        self.assertEqual(line, self.line(sha) + " (author not bound: GitHub API: HTTPError; listed fail closed)")

    def test_another_pr_number_than_named_is_listed_fail_closed_whoever_wrote_it(self):
        ac = load()
        sha, line = self.landed(ac, author="hosted-pulp-bot", number=13)
        self.assertIn("names #12 but GitHub merged it as #13; listed fail closed", line)

    def test_a_pr_head_other_than_the_reviewed_head_is_listed_fail_closed(self):
        ac = load()
        sha, line = self.landed(ac, author="hosted-pulp-bot", head="d" * 40)
        self.assertIn("is not the reviewed head", line)
        self.assertIn("listed fail closed", line)

    def test_no_pr_merged_as_the_commit_is_listed_fail_closed(self):
        ac = load()
        sha, line = self.landed(ac, author="hosted-pulp-bot", merged=False)
        self.assertIn("GitHub ties 0 merged PRs to the commit; listed fail closed", line)

    def test_no_pr_in_the_subject_takes_the_bound_pr(self):
        ac = load()
        sha, line = self.landed(ac, subject="pin the image")
        self.assertEqual(line, self.line(sha, subject="pin the image"))

    def test_a_direct_yes_on_a_direct_push_is_listed_fail_closed(self):
        ac = load()
        head = self.pr_head()
        sha = self.squash(head, f"Approved by Brian's Claude {EV}", subject="pin the image")
        self.event(ac, "yes", thread_keys=(COS,))
        self.head = head
        self.stub(ac, merged=False)
        self.assertEqual(ac.check_commit(sha)[0], "OK")
        line = ac.self_review(sha, "pin the image", ac.LANDED[sha])
        self.assertIn("#? ", line)
        self.assertIn("listed fail closed", line)

    def test_an_empty_login_with_keys_set_is_listed_fail_closed(self):
        ac = load()
        ac.SELF_LOGIN = ""
        sha, line = self.landed(ac, author="hosted-pulp-bot")
        self.assertEqual(line, self.line(sha) + " (SELF_REVIEW_LOGIN unset; listed fail closed)")

    def test_without_self_review_keys_nothing_is_recorded(self):
        ac = load(self_keys="")
        self.assertIsNone(self.landed(ac)[1])

    def test_a_digest_only_self_reviewed_squash_is_exempt_and_recorded(self):
        ac = load()
        (self.r / "d.yaml").write_text(f"image: ghcr.io/x@sha256:{'a' * 64}\n")
        git(self.r, "add", "d.yaml")
        git(self.r, "commit", "-q", "-m", "add the image")
        git(self.r, "checkout", "-q", "-b", "pin")
        (self.r / "d.yaml").write_text(f"image: ghcr.io/x@sha256:{'b' * 64}\n")
        git(self.r, "commit", "-q", "-am", "pin")
        self.head = git(self.r, "rev-parse", "HEAD")
        git(self.r, "checkout", "-q", "main")
        sha = self.squash(self.head, f"Approved by Brian's Claude {EV}", subject="pin the image (#12)")
        self.event(ac, f"review: pulp/hosted-agents#12 {self.head} approve")
        self.stub(ac)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            ac.main(["approval-check", "--since", "1970-01-01"])
        lines = out.getvalue().splitlines()
        i = next(n for n, l in enumerate(lines) if l.startswith(f"EXEMPT  {sha[:7]}"))
        self.assertEqual(lines[i + 1], self.line(sha, subject="pin the image (#12)"))

    def test_main_prints_the_record_after_the_ok_line(self):
        ac = load()
        sha, _ = self.landed(ac)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as done:
            ac.main(["approval-check", "--since", "1970-01-01"])
        self.assertEqual(done.exception.code, 0)
        lines = out.getvalue().splitlines()
        i = next(n for n, l in enumerate(lines) if l.startswith(f"OK      {sha[:7]}"))
        self.assertEqual(lines[i + 1], self.line(sha))
        self.assertIn("1 self reviewed", lines[-1])

    def test_the_public_api_read_and_its_failures(self):
        ac = load()
        seen = []
        sha = "c" * 40

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        answers = {
            "ok": b'[{"number": 12, "user": {"login": "bmbouter"}, "merge_commit_sha": "' + sha.encode() + b'", "head": {"sha": "' + b"h" * 40 + b'"}}]',
            "nouser": b'[{"number": 12, "merge_commit_sha": "' + sha.encode() + b'", "head": {"sha": "h"}}]',
            "notalist": b'{"message": "Not Found"}',
        }
        mode = []

        def urlopen(req, timeout):
            seen.append((req.full_url, req.get_header("Authorization"), timeout))
            if mode[-1] == "403":
                raise ac.urllib.error.HTTPError(req.full_url, 403, "rate limited", {}, None)
            return Answer(answers[mode[-1]])
        ac.urllib.request.urlopen, saved = urlopen, ac.urllib.request.urlopen
        try:
            mode.append("ok")
            self.assertEqual(ac.bound_author(sha, "12", "h" * 40), ("12", "bmbouter", None))
            mode.append("403")
            self.assertEqual(ac.bound_author(sha, "12", None), ("12", None, "GitHub API: HTTPError"))
            mode.append("nouser")
            self.assertEqual(ac.bound_author(sha, "12", None), ("12", None, "GitHub API: odd answer (KeyError)"))
            mode.append("notalist")
            self.assertEqual(ac.bound_author(sha, None, None), (None, None, "GitHub API: not a list of pulls"))
        finally:
            ac.urllib.request.urlopen = saved
        self.assertEqual(seen[0], (f"https://api.github.com/repos/pulp/hosted-agents/commits/{sha}/pulls", None, 20))


if __name__ == "__main__":
    unittest.main()
