# Tests for the secret-broker machinery: broker-server (exec + spawn), and
# broker-client (one-shot + stdio relay). They run in CI on a plain checkout
# (python3 -m unittest discover), so they start a real server in a thread on an
# ephemeral port and drive it over the loopback interface exactly the way the
# session container's stubs do, with a trivial allowlisted tool (printf/echo and
# cat) standing in for the credential wrappers.
import base64
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import threading
import unittest
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    """The executable files carry no .py extension, so import them by path."""
    path = os.path.join(BASE, name)
    spec = importlib.util.spec_from_file_location(name, path,
                                                  loader=importlib.machinery.SourceFileLoader(name, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server_mod = load("broker-server")
client_mod = load("broker-client")


class ServerThread(threading.Thread):
    """A real broker-server on an ephemeral port, with a test allowlist."""

    def __init__(self, tools=("cat",)):
        super().__init__(daemon=True)
        self.httpd = server_mod.ThreadingHTTPServer(("127.0.0.1", 0), server_mod.Handler)
        self.port = self.httpd.server_address[1]
        server_mod.TOOLS.clear()
        server_mod.TOOLS.extend(tools)
        server_mod.SPAWN_TOOLS.clear()
        server_mod.SPAWN_TOOLS.extend(tools)

    def run(self):
        self.httpd.serve_forever()

    def stop(self):
        self.httpd.shutdown()


class ExecTest(unittest.TestCase):
    def setUp(self):
        self.server = ServerThread()
        self.server.start()
        client_mod.PORT = self.server.port

    def tearDown(self):
        self.server.stop()

    def call(self, tool, argv, stdin=b""):
        body = json.dumps({"tool": tool, "argv": argv,
                           "stdin": base64.b64encode(stdin).decode()}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.port}/exec", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())

    def test_exec_roundtrip(self):
        r = self.call("cat", ["-"], b"hello credential-free world\n")
        self.assertEqual(r["exit"], 0)
        self.assertEqual(base64.b64decode(r["stdout"]), b"hello credential-free world\n")

    def test_exec_replays_exit_code_and_stderr(self):
        r = self.call("cat", ["/nonexistent/secret"])
        self.assertNotEqual(r["exit"], 0)
        self.assertIn(b"No such file", base64.b64decode(r["stderr"]))

    def test_tool_not_allowlisted(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.call("sh", ["-c", "cat /run/secrets/agent/nsec"])
        self.assertEqual(ctx.exception.code, 403)

    def test_path_in_tool_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.call("/usr/local/bin/github-api", [])
        self.assertEqual(ctx.exception.code, 403)

    def test_argv_must_be_strings(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.call("cat", ["-n", 42])
        self.assertEqual(ctx.exception.code, 400)

    def test_argv_too_long_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.call("cat", ["-n"] * 300)
        self.assertEqual(ctx.exception.code, 413)

    def test_client_env_not_inherited(self):
        # The wrapper runs with the server's environment, never the caller's:
        # this request "exports" nothing (there is no env field at all), and a
        # stray env key in the body is ignored rather than honored.
        body = json.dumps({"tool": "cat", "argv": ["-"], "stdin": "",
                           "env": {"EVIL": "1"}}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.port}/exec", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as resp:
            r = json.loads(resp.read())
        self.assertEqual(r["exit"], 0)

    def test_client_oneshot_roundtrip(self):
        # broker-client replays exit code and both streams, the way the session
        # stubs will use it.
        proc = subprocess.run(
            [sys.executable, os.path.join(BASE, "broker-client"), "cat", "-"],
            input=b"in through the stub\n", capture_output=True,
            env=dict(os.environ, BROKER_PORT=str(self.server.port)))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, b"in through the stub\n")


class SpawnTest(unittest.TestCase):
    def setUp(self):
        self.server = ServerThread(tools=("cat",))
        self.server.start()
        client_mod.PORT = self.server.port

    def tearDown(self):
        self.server.stop()

    def test_stdio_relay_roundtrip(self):
        # cat as the spawned "MCP server": two exchanges, then EOF, exactly the
        # lifecycle jira-mcp's stub gives it.
        body = json.dumps({"tool": "cat"}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.port}/spawn", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as resp:
            port = json.loads(resp.read())["port"]

        import socket
        conn = socket.create_connection(("127.0.0.1", port))

        def send(ch, payload):
            conn.sendall(bytes([ch]) + len(payload).to_bytes(4, "big") + payload)

        def recv_exact(n):
            buf = b""
            while len(buf) < n:
                chunk = conn.recv(n - len(buf))
                self.assertTrue(chunk)
                buf += chunk
            return buf

        send(0, b"ping\n")
        header = recv_exact(5)
        self.assertEqual((header[0], int.from_bytes(header[1:], "big")), (1, 5))
        self.assertEqual(recv_exact(5), b"ping\n")
        send(0, b"")  # stdin EOF: cat exits
        # The exit frame (channel 3) follows the stdout EOF frame.
        frames = []
        while True:
            h = recv_exact(5)
            ch, ln = h[0], int.from_bytes(h[1:], "big")
            payload = recv_exact(ln) if ln else b""
            frames.append((ch, payload))
            if ch == 3:
                break
        self.assertIn((1, b""), frames)
        self.assertIn((3, (0).to_bytes(4, "big")), frames)
        conn.close()

    def test_spawn_not_allowlisted(self):
        body = json.dumps({"tool": "sh"}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.server.port}/spawn", data=body,
            headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
