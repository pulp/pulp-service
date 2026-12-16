# The nsec handover half of the secret-broker split (leak-proofing PR 3): the
# session container will carry its nsec as a BUZZ_PRIVATE_KEY secretKeyRef env
# instead of a mounted Secret, so agent-entrypoint must accept the key from
# either place. Runs the real entrypoint against a fake buzz-acp and a file://
# definition repo (the same harness agent-entrypoint_stop_test.sh uses), and
# checks what the fake buzz-acp actually received in its environment. Run by
# test-buzz-agent-base.yml (unittest discover) on every agent-base change.
import os
import subprocess
import tempfile
import time
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NsecTest(unittest.TestCase):
    def setUp(self):
        self.w = tempfile.TemporaryDirectory()
        w = self.w.name
        for d in ("bin", "sec", "home", "state", "out"):
            os.makedirs(os.path.join(w, d))
        # definition-env and agent-stop-hold sit beside agent-entrypoint and
        # must be on PATH; the fake buzz-acp below replaces buzz-acp itself.
        for f in ("agent-entrypoint", "definition-env", "agent-stop-hold"):
            src = os.path.join(BASE, f)
            dst = os.path.join(w, "bin", f)
            with open(src, "rb") as fi, open(dst, "wb") as fo:
                fo.write(fi.read())
            os.chmod(dst, 0o755)
        # The fake buzz-acp records the BUZZ_PRIVATE_KEY it was handed, then
        # idles like a running buzz-acp does.
        acp = os.path.join(w, "bin", "fake-acp")
        with open(acp, "w") as f:
            f.write('#!/bin/bash\nprintf \'%s\' "$BUZZ_PRIVATE_KEY" > "$NSEEN"\nexec sleep 300\n')
        os.chmod(acp, 0o755)
        # A one-commit definition repo with one agent, t.
        repo = os.path.join(w, "repo")
        agent = os.path.join(repo, ".buzz", "agents", "t")
        os.makedirs(agent)
        with open(os.path.join(agent, "agent.yaml"), "w") as f:
            f.write("display_name: T\nparallelism: 1\nrelay: wss://relay.invalid\n")
        with open(os.path.join(agent, "charter.md"), "w") as f:
            f.write("# t\n")
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
               "PATH": os.environ["PATH"]}
        subprocess.run(["git", "-c", "init.defaultBranch=main", "init", "-q", repo],
                       check=True, env=env)
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True, env=env)
        subprocess.run(["git", "-C", repo, "commit", "-qm", "def"], check=True, env=env)
        self.w_path = w
        self.repo = repo
        self.nseen = os.path.join(w, "out", "nseen")

    def tearDown(self):
        self.w.cleanup()

    def env(self, extra):
        env = dict(os.environ)
        env.update({
            "PATH": os.path.join(self.w_path, "bin") + os.pathsep + os.environ["PATH"],
            "HOME": os.path.join(self.w_path, "home"),
            "AGENT_SLUG": "t",
            "AGENT_REVISION": "test",
            "AGENT_DEFINITION_REPO": "file://" + self.repo,
            "AGENT_DEFINITION_REF": "main",
            "AGENT_STATE_DIR": os.path.join(self.w_path, "state"),
            "AGENT_SECRET_DIR": os.path.join(self.w_path, "sec"),
            "AGENT_GIT_IDENTITY": "user",
            "BUZZ_ACP_BIN": "fake-acp",
            "NSEEN": self.nseen,
            # A fast stop path, though the test kills the session outright.
            "AGENT_STOP_IDLE_SECONDS": "1",
            "AGENT_STOP_HOLD_SECONDS": "3",
        })
        env.pop("BUZZ_PRIVATE_KEY", None)
        env.update(extra)
        return env

    def start(self, extra):
        return subprocess.Popen(
            ["agent-entrypoint"],
            env=self.env(extra),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def wait_for_nseen(self, proc, want, timeout=60):
        """Kill the session once the fake acp has written the key it received."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if os.path.exists(self.nseen):
                with open(self.nseen) as f:
                    got = f.read()
                os.killpg(proc.pid, 15)
                proc.wait(timeout=30)
                proc.stdout.close()
                self.assertEqual(got, want)
                return
            if proc.poll() is not None:
                out = proc.stdout.read().decode("utf-8", "replace")
                self.fail(f"agent-entrypoint exited {proc.returncode} before the fake acp "
                          f"received its key:\n{out}")
            time.sleep(0.2)
        os.killpg(proc.pid, 9)
        self.fail("the fake acp never received BUZZ_PRIVATE_KEY")

    def test_nsec_from_file(self):
        with open(os.path.join(self.w_path, "sec", "nsec"), "w") as f:
            f.write("nsec-from-file")
        self.wait_for_nseen(self.start({}), "nsec-from-file")

    def test_nsec_from_env_when_no_file(self):
        self.wait_for_nseen(self.start({"BUZZ_PRIVATE_KEY": "nsec-from-env"}),
                            "nsec-from-env")

    def test_file_wins_over_env(self):
        with open(os.path.join(self.w_path, "sec", "nsec"), "w") as f:
            f.write("nsec-from-file")
        self.wait_for_nseen(self.start({"BUZZ_PRIVATE_KEY": "nsec-from-env"}),
                            "nsec-from-file")

    def test_no_nsec_anywhere_refuses_to_start(self):
        proc = self.start({})
        out, _ = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("nsec missing", out.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
