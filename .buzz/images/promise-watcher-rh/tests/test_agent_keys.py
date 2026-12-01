"""promise-watcher reads an agent role's key from agents/<role>/agent.yaml (2026-11-17), as merge-bot does."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import watcher as w  # noqa: E402

# The copied Personal tests use decision refs as ordinary blocks; RH runs with no board (BOARD_REPO = ""), which
# test_rh.py checks. Here the board is on, so those paths stay tested.
w.BOARD_REPO = "test/board"

COS, OLD, NEW = "4d" * 32, "c2" * 32, "50" * 32
CHART = f"""roles:
  cos-rh: {{pubkey: {COS}, github: [cos]}}
  frames: {{reports_to: cos-rh}}
  music: {{pubkey: {OLD}, reports_to: cos-rh}}
"""


class AgentKeys(unittest.TestCase):
    def test_agent_yaml_names_an_agent_roles_key(self):
        texts = {"frames": f'pubkey: "{NEW}"\n', "cos-rh": f'pubkey: "{OLD}"\n'}
        org = w.load_org(CHART, texts.get)
        self.assertEqual(org["frames"], (NEW, "cos-rh"))
        self.assertEqual(org["cos-rh"], (COS, None))  # a chief never takes agent.yaml's key
        self.assertEqual(org["music"], ("", "cos-rh"))  # an agent role never takes the chart's key

    def test_without_agent_texts_it_reads_as_before(self):
        self.assertEqual(w.load_org(CHART)["frames"], ("", "cos-rh"))

    def test_world_now_reads_agent_yaml_from_the_agents_repo(self):
        files = {(w.AGENTS_REPO, w.ORG_PATH): CHART, (w.AGENTS_REPO, ".buzz/agents/frames/agent.yaml"): f'pubkey: "{NEW}"\n',
                 (w.AGENTS_REPO, w.PROMISES_PATH): "# Promises\n"}
        saved = w.gh_file, w.board_ids
        import urllib.error
        failing = set()

        def gh_file(repo, path, ref="main"):
            if path in failing:
                raise urllib.error.HTTPError("u", 502, "bad gateway", {}, None)
            if (repo, path) in files:
                return files[(repo, path)]
            raise urllib.error.HTTPError("u", 404, "not found", {}, None)
        w.gh_file = gh_file
        try:
            org = w.agent_org(w.AGENTS_REPO)
            failing.add(".buzz/agents/frames/agent.yaml")
            with self.assertRaises(urllib.error.HTTPError):  # only a 404 is "no such agent"
                w.agent_org(w.AGENTS_REPO)
        finally:
            w.gh_file, w.board_ids = saved
        self.assertEqual(org["frames"][0], NEW)
        self.assertEqual(org["music"][0], "")

    def test_a_role_others_report_to_keeps_the_charts_key(self):
        chart = CHART + "  sub: {reports_to: frames}\n"
        self.assertEqual(w.load_org(chart, {"frames": f'pubkey: "{NEW}"\n'}.get)["frames"], ("", "cos-rh"))


if __name__ == "__main__":
    unittest.main()
