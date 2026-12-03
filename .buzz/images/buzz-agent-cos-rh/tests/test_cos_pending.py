"""cos-pending: config fails closed with no env file, no baked-in keys.

Run: python3 -m unittest discover -s .buzz/images/buzz-agent-cos-rh/tests
"""
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("cos_pending", os.path.join(HERE, "..", "bin", "cos-pending"))
_spec = importlib.util.spec_from_loader("cos_pending", _loader)
t = importlib.util.module_from_spec(_spec)
_loader.exec_module(t)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self._pending_env = os.environ.pop("PENDING_ENV", None)
        # Off-image tests: BAKED_ENV exists inside the running agent image, so
        # point it at a path that is absent for every test here.
        self._baked_env = t.BAKED_ENV
        t.BAKED_ENV = os.path.join(HERE, "absent-approval-check.env")

    def tearDown(self):
        t.BAKED_ENV = self._baked_env
        if self._pending_env is not None:
            os.environ["PENDING_ENV"] = self._pending_env
        else:
            os.environ.pop("PENDING_ENV", None)

    def test_no_file_fails_closed(self):
        """No BAKED_ENV and no PENDING_ENV: CHECK FAILED, never a fallback key set."""
        with tempfile.TemporaryDirectory() as d:
            absent = os.path.join(d, "absent.env")
            self.assertFalse(os.path.exists(absent))
            os.environ["PENDING_ENV"] = absent
            with self.assertRaises(t.CheckFailed) as cm:
                t.config()
            self.assertNotIn("APPROVER_KEYS", str(cm.exception))

    def test_no_personal_keys_in_source(self):
        """The binary names no Personal key or channel anywhere."""
        with open(os.path.join(HERE, "..", "bin", "cos-pending")) as f:
            src = f.read()
        for personal in ("e5abab3a", "c1842310", "80fe6edf", "737366af", "e7b736a9"):
            self.assertNotIn(personal, src, f"Personal identity {personal} still named")

    def test_env_file_supplies_keys(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write("APPROVER_KEYS=aa\nGM_KEY=bb\nAPPROVAL_CHANNELS=ch1,ch2\nCOS_KEY=cc\n")
            path = f.name
        os.environ["PENDING_ENV"] = path
        try:
            c = t.config()
            self.assertEqual(c["approvers"], {"aa"})
            self.assertEqual(c["gm"], "bb")
            self.assertEqual(c["channels"], ["ch1", "ch2"])
            self.assertEqual(c["cos"], "cc")
        finally:
            os.unlink(path)

    def test_env_file_missing_required_fails(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write("APPROVER_KEYS=aa\n")
            path = f.name
        os.environ["PENDING_ENV"] = path
        try:
            with self.assertRaises(t.CheckFailed):
                t.config()
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
