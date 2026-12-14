# Tests for the leak alarm: the pattern list catches every credential shape
# Brian named (and their plain neighbors), the incremental scan follows a
# growing transcript and resets on rotation, each hit posts once, and a failed
# post retries. All without ever putting a real credential in a message: the
# fake post function records what would be sent and the tests assert the value
# never appears in it.
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    """The executable files carry no .py extension, so import them by path."""
    path = os.path.join(BASE, name)
    spec = importlib.util.spec_from_file_location(name, path,
                                                  loader=importlib.machinery.SourceFileLoader(name, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alarm_mod = load("leak-alarm")


class FakePost:
    """Records every attempted post; can be made to fail."""

    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def __call__(self, content):
        if self.fail:
            return False
        self.sent.append(content)
        return True


class PatternsTest(unittest.TestCase):
    def test_every_named_pattern_hits(self):
        samples = {
            "ghp_ (GitHub classic token)": "token ghp_0123456789abcdefghijklm",
            "github_pat_ (GitHub fine-grained token)": "github_pat_11ABCDEFG0123456789_abc",
            "gho_ (GitHub OAuth token)": "gho_0123456789abcdefghijklm",
            "AKIA (AWS access key id)": "AKIAIOSFODNN7EXAMPLE",
            "ASIA (AWS temporary access key id)": "ASIAIOSFODNN7EXAMPLE",
            "nsec1 (Nostr private key)": "nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",
            "xoxb- (Slack bot token)": "xoxb-1234567890-abcdef",
            "glpat- (GitLab token)": "glpat-AbCdEf123456",
            "ATATT (Atlassian API token)": "ATATT3xFfGF0abcdef123456",
            "Bearer <long token>": "Authorization: Bearer abcdef1234567890abcd",
        }
        for name, sample in samples.items():
            hits = dict(alarm_mod.find_patterns(sample))
            self.assertIn(name, hits, f"pattern {name} did not match {sample!r}")

    def test_ordinary_text_is_quiet(self):
        self.assertEqual(alarm_mod.find_patterns("curl -s https://example.com | jq .count"), [])
        # Short bearer words and short AKIA-like strings do not count.
        self.assertEqual(alarm_mod.find_patterns("Bearer abc AKIA short"), [])
        self.assertEqual(alarm_mod.find_patterns("ghp_short"), [])


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.proj = os.path.join(self.root, "agent", "claude", "projects", "p")
        os.makedirs(self.proj)
        self.path = os.path.join(self.proj, "session.jsonl")
        self.post = FakePost()
        self.alarm = alarm_mod.Alarm(post_fn=self.post)
        self.alarm_root = alarm_mod.ROOT
        alarm_mod.ROOT = self.root

    def tearDown(self):
        alarm_mod.ROOT = self.alarm_root
        self.tmp.cleanup()

    def write(self, text):
        with open(self.path, "a") as f:
            f.write(text)

    def test_incremental_scan_reports_each_hit_once(self):
        self.write('{"line": "harmless"}\n')
        self.assertEqual(self.alarm.scan_once(), [])
        # A leaked token appended after the first scan is still caught.
        self.write('{"line": "the token is ghp_0123456789abcdefghijklm"}\n')
        hits = self.alarm.scan_once()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][1], "ghp_ (GitHub classic token)")
        self.alarm.report(hits)
        self.assertEqual(len(self.post.sent), 1)
        # The same token again in the same file: reported once, not spammed.
        self.write('{"line": "again ghp_0123456789abcdefghijklm"}\n')
        self.alarm.report(self.alarm.scan_once())
        self.assertEqual(len(self.post.sent), 1)

    def test_value_never_in_the_post(self):
        self.write('the token is ghp_0123456789abcdefghijklm\n')
        self.alarm.report(self.alarm.scan_once())
        self.assertEqual(len(self.post.sent), 1)
        self.assertNotIn("ghp_0123456789", self.post.sent[0])
        self.assertIn("ghp_", self.post.sent[0])

    def test_failed_post_retries(self):
        self.write("AKIAIOSFODNN7EXAMPLE\n")
        self.post.fail = True
        self.alarm.report(self.alarm.scan_once())
        self.assertEqual(self.post.sent, [])
        self.post.fail = False
        self.alarm.report(self.alarm.scan_once())
        self.assertEqual(len(self.post.sent), 1)

    def test_rotation_reads_the_new_file_from_zero(self):
        self.write("old content, no tokens\n")
        self.alarm.scan_once()
        # Claude Code rotates: a fresh inode with the same name.
        os.remove(self.path)
        self.write("fresh nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq\n")
        hits = self.alarm.scan_once()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][1], "nsec1 (Nostr private key)")

    def test_inode_reuse_rereads_from_start(self):
        # Linux (ext4) often hands a removed transcript's inode number to
        # the replacement file, so the rotation above can land on the same
        # inode; inode alone must never be the file's identity. Reproduce
        # that deterministically by keeping the inode: rewrite in place.
        self.write("old content, no tokens\n" * 20)
        self.alarm.scan_once()
        ino = os.stat(self.path).st_ino
        with open(self.path, "w") as f:
            f.write("fresh nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq at head\n" + "pad\n" * 30)
        self.assertEqual(os.stat(self.path).st_ino, ino)
        hits = self.alarm.scan_once()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][1], "nsec1 (Nostr private key)")


if __name__ == "__main__":
    unittest.main()
