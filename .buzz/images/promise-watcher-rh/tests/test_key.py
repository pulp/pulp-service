"""The watcher reads its key as hex or a bech32 nsec, and a bad key never reaches a message (2026-12-04: the Vault
secret holds an nsec, and int(raw, 16) put it into every crash traceback in the pod log)."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import watcher as w  # noqa: E402

# A throwaway test key (secret key 1): hex, its nsec, and its x-only public key, the generator's x.
HEX = "00" * 31 + "01"
NSEC = "nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqsmhltgl"
PUB = "79be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"


class Key(unittest.TestCase):
    def test_hex_and_nsec_give_the_same_key(self):
        self.assertEqual(w.secret_key(HEX), 1)
        self.assertEqual(w.secret_key(NSEC), 1)
        self.assertEqual(w.secret_key(NSEC.upper()), 1)
        self.assertEqual(w._mul(w._G, w.secret_key(NSEC))[0].to_bytes(32, "big").hex(), PUB)

    def test_a_bad_key_exits_without_the_value(self):
        bad = [NSEC[:-1] + ("q" if NSEC[-1] != "q" else "p"),  # checksum
               "nsec1" + "b" * 58,                          # a character outside bech32
               "ab" * 31,                                    # 31 bytes
               "zz" * 32,                                    # not hex
               "00" * 32,                                    # zero
               "ff" * 32]                                    # past the curve order
        for raw in bad:
            out = io.StringIO()
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(out):
                w.secret_key(raw)
            msg = str(cm.exception.code) + out.getvalue()
            self.assertNotIn(raw, msg, raw)
            self.assertNotIn(raw[5:15], msg, raw)
            self.assertTrue(cm.exception.__suppress_context__, "the ValueError (which can hold the value) is hidden")


if __name__ == "__main__":
    unittest.main()
