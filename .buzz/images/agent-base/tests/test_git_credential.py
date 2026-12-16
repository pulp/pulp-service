# The git push half of the secret-broker proof (leak-proofing PR 2.5):
# git-credential-broker must answer `get` for exactly the two push hosts
# (github.com, gitlab.cee.redhat.com), take the token from the environment or
# the mounted files, refuse every other host and protocol with silence (so git
# falls through and fails loudly), and never write anything to disk. Runs the
# real script with BROKER_MODE=1 against a fake secret dir, the same way the
# session runs the stub against the sidecar. Run by test-buzz-agent-base.yml
# (unittest discover) on every agent-base change.
import os
import subprocess
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPER = os.path.join(BASE, "git-credential-broker")


def run_helper(args, stdin_text, env):
    # env arrives already cleaned of this pod's real token variables.
    return subprocess.run(
        [HELPER] + args, input=stdin_text, capture_output=True, text=True, env=env
    )


class GitCredentialBrokerTest(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.TemporaryDirectory()
        self.sec = os.path.join(self.w.name, "sec")
        os.makedirs(self.sec)

    def tearDown(self):
        self.w.cleanup()

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITLAB_TOKEN", "GITHUB_TOKEN_FILE")}
        env.update(BROKER_MODE="1", AGENT_SECRET_DIR=self.sec, **extra)
        return env

    def test_get_github_from_env(self):
        r = run_helper(
            ["get"], "protocol=https\nhost=github.com\n\n",
            self.env(GH_TOKEN="tok-env"),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("username=hosted-pulp-bot\n", r.stdout)
        self.assertIn("password=tok-env\n", r.stdout)
        self.assertTrue(r.stdout.endswith("\n\n"))

    def test_get_github_from_secret_file(self):
        with open(os.path.join(self.sec, "GH_TOKEN"), "w") as f:
            f.write("tok-file")
        r = run_helper(
            ["get"], "protocol=https\nhost=github.com\n\n", self.env()
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("password=tok-file\n", r.stdout)

    def test_get_github_from_token_file_env(self):
        ghdir = os.path.join(self.w.name, "github")
        os.makedirs(ghdir)
        with open(os.path.join(ghdir, "token"), "w") as f:
            f.write("tok-tf")
        r = run_helper(
            ["get"], "protocol=https\nhost=github.com\n\n",
            self.env(GITHUB_TOKEN_FILE=os.path.join(ghdir, "token")),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("password=tok-tf\n", r.stdout)

    def test_get_gitlab_from_secret_file(self):
        with open(os.path.join(self.sec, "GITLAB_TOKEN"), "w") as f:
            f.write("tok-gl")
        r = run_helper(
            ["get"], "protocol=https\nhost=gitlab.cee.redhat.com\n\n", self.env()
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("username=alcove-bot\n", r.stdout)
        self.assertIn("password=tok-gl\n", r.stdout)

    def test_other_host_is_silence(self):
        with open(os.path.join(self.sec, "GH_TOKEN"), "w") as f:
            f.write("tok")
        r = run_helper(
            ["get"], "protocol=https\nhost=bitbucket.org\n\n", self.env()
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_http_is_silence(self):
        r = run_helper(["get"], "protocol=http\nhost=github.com\n\n", self.env())
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_store_and_erase_are_noops(self):
        for op in ("store", "erase"):
            r = run_helper([op], "protocol=https\nhost=github.com\n", self.env())
            self.assertEqual(r.returncode, 0, op)
            self.assertEqual(r.stdout, "", op)

    def test_missing_token_fails_loudly(self):
        r = run_helper(
            ["get"], "protocol=https\nhost=github.com\n\n", self.env()
        )
        self.assertEqual(r.returncode, 1)
        self.assertIn("no token", r.stderr)

    def test_nothing_is_written_to_disk(self):
        with open(os.path.join(self.sec, "GH_TOKEN"), "w") as f:
            f.write("tok")
        run_helper(["get"], "protocol=https\nhost=github.com\n\n", self.env())
        # The helper opens no file for writing anywhere: no .git-credentials
        # exists and the secret dir still holds only the fixture.
        self.assertEqual(sorted(os.listdir(self.sec)), ["GH_TOKEN"])
        for root, dirs, files in os.walk(self.w.name):
            self.assertNotIn(".git-credentials", files + dirs)


if __name__ == "__main__":
    unittest.main()
