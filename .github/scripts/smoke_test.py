"""Smoke test: modules import, client and server start, multiplayer connects.

Run from the repository root:
    python .github/scripts/smoke_test.py

Kept under .github/scripts because tests/ is deliberately not versioned.

The CI syntax check cannot catch a broken dependency (e.g. after a Dependabot
bump), a crash on startup or a broken network handshake. This test runs the
real client and server headless (SDL dummy drivers) in a throwaway HOME.
"""
from __future__ import annotations

import importlib
import os
import pkgutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STARTUP_SECONDS = 10


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SmokeTest(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.env = dict(
            os.environ,
            SDL_VIDEODRIVER="dummy",
            SDL_AUDIODRIVER="dummy",
            HOME=self._home.name,
            APPDATA=self._home.name,
            PYTHONUNBUFFERED="1",
        )
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self._home.cleanup()

    def _start(self, *args: str) -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, *args], cwd=ROOT, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        self.procs.append(proc)
        return proc

    def _run_for(self, proc: subprocess.Popen, seconds: float) -> tuple[bool, str]:
        """Returns (still_running_after_seconds, output)."""
        try:
            output, _ = proc.communicate(timeout=seconds)
            return False, output
        except subprocess.TimeoutExpired:
            proc.kill()
            output, _ = proc.communicate()
            return True, output

    def test_all_modules_import(self):
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
        sys.path.insert(0, ROOT)
        import src
        failures = []
        for module in pkgutil.walk_packages(src.__path__, "src."):
            try:
                importlib.import_module(module.name)
            except Exception as exc:  # report all failures at once
                failures.append(f"{module.name}: {exc!r}")
        self.assertEqual(failures, [], "\n" + "\n".join(failures))

    def test_client_starts(self):
        running, output = self._run_for(self._start("main.py"), STARTUP_SECONDS)
        self.assertTrue(running, f"client exited early:\n{output}")
        self.assertNotIn("Traceback", output, output)

    def test_server_accepts_client_and_stops_on_sigterm(self):
        port = _free_port()
        server = self._start("server.py", "--host", "127.0.0.1", "--port", str(port))
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                self.assertIsNone(server.poll(), "server exited during startup")
                time.sleep(0.5)
        else:
            self.fail("server did not start listening within 30 s")

        client = self._start("main.py", "--connect", f"127.0.0.1:{port}", "--name", "Smoke")
        running, client_output = self._run_for(client, STARTUP_SECONDS)
        self.assertTrue(running, f"client exited early:\n{client_output}")
        self.assertIn("Connected!", client_output, client_output)
        self.assertNotIn("Traceback", client_output, client_output)

        # systemctl stop / docker stop send SIGTERM; the server must honour it
        server.send_signal(signal.SIGTERM)
        try:
            server_output, _ = server.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("server ignored SIGTERM")
        self.assertIn("connected", server_output, server_output)
        self.assertNotIn("Traceback", server_output, server_output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
