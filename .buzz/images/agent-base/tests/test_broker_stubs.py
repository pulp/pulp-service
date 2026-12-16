# The leak-proofing proof for the agent images (goal item 2, the build-test
# half): every credential-holding wrapper must forward to the secret-broker
# sidecar (exec broker-client) BEFORE its first secret-path reference, so a
# session that runs one can never reach a mounted file, and BROKER_MODE must
# gate the local path. cos-tick must read no token file itself. Run by
# test-broker-stubs.yml whenever any agent image's wrappers change.
import os
import unittest

IMAGES = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def wrapper(image, name):
    path = os.path.join(IMAGES, image, "bin", name)
    with open(path) as f:
        return f.read(), path


class ForwardingTest(unittest.TestCase):
    def check(self, image, name, stdio=False):
        src, path = wrapper(image, name)
        self.assertIn("BROKER_MODE", src, f"{path} has no BROKER_MODE guard")
        guard = src.index("BROKER_MODE")
        fwd = src.index("exec broker-client")
        self.assertLess(guard, fwd, f"{path}: the guard must come first")
        if stdio:
            self.assertIn("--stdio", src[guard:fwd + 40], f"{path} must use the stdio bridge")
        # A secret reference before the guard would run in the session
        # container: forbidden. After it is the sidecar's local path.
        secret = src.find("/run/secrets")
        if secret != -1:
            self.assertLess(fwd, secret, f"{path} touches a secret path before forwarding")

    def test_cos_rh(self):
        self.check("buzz-agent-cos-rh", "github-api")

    def test_auditor_rh(self):
        self.check("buzz-agent-auditor-rh", "transcripts-get")

    def test_pulpbot(self):
        for name in ("sumo-search", "cloudwatch-logs", "pulp-api", "gabi-query",
                     "reach-selftest"):
            self.check("buzz-agent-pulpbot", name)
        self.check("buzz-agent-pulpbot", "jira-mcp", stdio=True)
        # jira-selftest is python; its guard execs broker-client too.
        src, path = wrapper("buzz-agent-pulpbot", "jira-selftest")
        self.assertIn('os.execvp("broker-client"', src, path)
        self.assertLess(src.index("os.execvp"), src.index("/run/secrets"), path)

    def test_experiments_rh(self):
        for name in ("sumo-search", "cloudwatch-logs", "gabi-query", "clearance-watch"):
            self.check("buzz-agent-experiments-rh", name)
        self.check("buzz-agent-experiments-rh", "jira-mcp", stdio=True)
        src, path = wrapper("buzz-agent-experiments-rh", "jira-selftest")
        self.assertIn('os.execvp("broker-client"', src, path)
        self.assertLess(src.index("os.execvp"), src.index("/run/secrets"), path)

    def test_cos_tick_reads_no_token_file(self):
        src, path = wrapper("buzz-agent-cos-rh", "cos-tick")
        self.assertNotIn("GITHUB_TOKEN_FILE", src, path)
        self.assertIn("github-api", src, path)

    def test_glab_stubs(self):
        for image in ("buzz-agent-pulpbot", "buzz-agent-experiments-rh"):
            src, path = wrapper(image, "glab")
            self.assertIn("BROKER_MODE", src, path)
            guard = src.index("BROKER_MODE")
            fwd = src.index("exec broker-client")
            self.assertLess(guard, fwd, f"{path}: the guard must come first")
            # The sidecar path runs the real glab, not the stub, and reads the
            # token only after BROKER_MODE is set.
            self.assertIn("exec /usr/bin/glab", src, path)
            self.assertLess(guard, src.index("/usr/bin/glab"), path)
            self.assertLess(fwd, src.index("$SEC/GITLAB_TOKEN"), path)

    def test_git_credential_broker_guard(self):
        with open(os.path.join(IMAGES, "agent-base", "git-credential-broker")) as f:
            src = f.read()
        self.assertIn("BROKER_MODE", src)
        guard = src.index("BROKER_MODE")
        fwd = src.index("exec broker-client")
        self.assertLess(guard, fwd, "the guard must come first")
        # The session-side stub reads no token: the first token read (env or
        # file) comes only after the forward. The doc comment may name the
        # paths, so pin the reads themselves.
        self.assertLess(fwd, src.index("tok=$GH_TOKEN"), "token read before forwarding")
        self.assertLess(fwd, src.index('tok=$(cat "$SEC/GH_TOKEN")'),
                        "token file read before forwarding")

    def test_entrypoints_write_no_credential_store(self):
        # PR 2.5 of the leak-proofing goal: git push asks the sidecar through
        # git-credential-broker, so no entrypoint writes .git-credentials and
        # each one configures the helper.
        shims = [
            ("buzz-agent-cos-rh", "staff-entrypoint"),
            ("buzz-agent-auditor-rh", "staff-entrypoint"),
            ("buzz-agent-pulpbot", "pulpbot-entrypoint"),
            ("buzz-agent-experiments-rh", "experiments-entrypoint"),
        ]
        for image, name in shims:
            src, path = wrapper(image, name)
            self.assertNotIn(".git-credentials", src, path)
            self.assertNotIn("credential.helper store", src, path)
            self.assertIn("credential.helper /usr/local/bin/git-credential-broker", src, path)
        # The two agents whose standing tokens used to be exported into the
        # session environment no longer export them: the broker stubs hold them.
        for image, name in shims[2:]:
            src, path = wrapper(image, name)
            self.assertNotIn("export_secret GITLAB_TOKEN", src, path)
            self.assertNotIn("export_secret GH_TOKEN", src, path)


if __name__ == "__main__":
    unittest.main()
