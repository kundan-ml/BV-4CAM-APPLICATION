"""Desktop parent lifecycle checks with temporary, non-HALCON child services."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stderr
import ctypes
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from app.core.config import Settings
import launcher


FAKE_SERVICE = r'''
import faulthandler, json, os, signal, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from pathlib import Path

mode = sys.argv[1] if len(sys.argv) > 1 else "frontend"
port = int(sys.argv[2] if mode == "backend" else os.environ["PORT"])
root = Path(os.environ["LENS_TEST_EVENTS_DIR"])
faulthandler.enable()
faulthandler.dump_traceback_later(10)
print("Starting fixture", mode, "pid", os.getpid(), "port", port, flush=True)
if mode == "frontend":
    # A UI child must receive EOF independently while the desktop control pipe
    # remains open. Inheriting that pipe would block here and fail readiness.
    assert sys.stdin.read(1) == "", "Frontend unexpectedly inherited input"
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"ok":true,"halcon_ready":true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *_args): pass
class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
server = LocalServer(("127.0.0.1", port), Handler)
print("Listening", mode, server.server_address, flush=True)
(root / (mode + ".json")).write_text(json.dumps({"pid": os.getpid(), "port": server.server_port, "browser_lifecycle": os.environ.get("LENS_BROWSER_LIFECYCLE")}))
if mode == "backend":
    def parent_closed():
        sys.stdin.read()
        (root / "backend-graceful.txt").write_text("stdin EOF")
        server.shutdown()
    threading.Thread(target=parent_closed, daemon=True).start()
else:
    def terminate(_number, _frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
try:
    server.serve_forever(poll_interval=.05)
finally:
    server.server_close()
'''


DRIVER = r'''
import faulthandler, os, sys
from pathlib import Path
trace = (Path(os.environ["LENS_TEST_EVENTS_DIR"]) / "startup-stacks.log").open("w")
faulthandler.enable(trace)
faulthandler.dump_traceback_later(20, file=trace)
import launcher
import app.core.launcher_control as control
fake = Path(os.environ["LENS_TEST_FAKE_SERVICE"])
launcher.backend_command = lambda: [sys.executable, str(fake), "backend", os.environ["APP_PORT"]]
launcher.frontend_paths = lambda config: (Path(sys.executable), fake)
control.registry_directory = lambda: Path(os.environ["LENS_DATA_DIR"]) / "instances"
raise SystemExit(launcher.main(sys.argv[1:]))
'''


def process_running(pid: int) -> bool:
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


class DesktopLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="desktop-lifecycle-")
        self.root = Path(self.temporary.name).resolve()
        self.data = self.root / "data"
        self.data.mkdir()
        self.patches = ExitStack()
        # Keep all profile/registry writes in this test's private directory.
        # Clearing the real environment must not make Windows Path.home fail.
        environment = {"LENS_DATA_DIR": str(self.data),
                       "LOCALAPPDATA": str(self.root / "local-app-data"),
                       "USERPROFILE": str(self.root)}
        if os.name == "nt":
            environment.update({key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ})
        self.patches.enter_context(patch.dict(os.environ, environment, clear=True))

    def tearDown(self) -> None:
        self.patches.close()
        self.temporary.cleanup()

    def settings(self, **overrides) -> Settings:
        return Settings(_env_file=None, **overrides)

    def test_desktop_flags_enable_parent_management_and_absolute_handshake(self) -> None:
        ready = self.root / "ready.json"
        args = launcher.configure_arguments(["--desktop-managed", "--no-browser", "--ready-file", str(ready)])
        self.assertTrue(args.desktop_managed)
        self.assertTrue(args.no_browser)
        self.assertEqual(os.environ["LENS_DESKTOP_MANAGED"], "1")
        self.assertEqual(os.environ["LENS_DESKTOP_READY_FILE"], str(ready))

    def test_handshake_requires_desktop_management_and_absolute_path(self) -> None:
        for arguments in (["--ready-file", str(self.root / "ready.json")],
                          ["--desktop-managed", "--ready-file", "relative.json"]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                launcher.configure_arguments(arguments)
            self.assertEqual(error.exception.code, 2)

    def test_wait_ready_stopping_event_cancels_before_network_or_timeout(self) -> None:
        stopping = threading.Event(); stopping.set()
        opener = Mock()
        with patch.object(launcher, "build_opener", return_value=opener), self.assertRaises(KeyboardInterrupt):
            launcher.wait_ready("http://127.0.0.1:1", [], 20, stopping=stopping)
        opener.open.assert_not_called()

    def test_private_control_startup_never_requires_reverse_dns(self) -> None:
        from app.core.launcher_control import LauncherControl
        with patch("socket.getfqdn", side_effect=AssertionError("Loopback must not query DNS")):
            control = LauncherControl([3000])
        self.addCleanup(control.server.server_close)
        self.assertEqual(control.server.server_address[0], "127.0.0.1")
        self.assertGreater(control.server.server_port, 0)

    def test_wait_ready_observes_cancellation_after_an_unsuccessful_probe(self) -> None:
        stopping = threading.Event()
        opener = Mock()
        def fail_and_stop(*_args, **_kwargs):
            stopping.set()
            raise OSError("Not listening yet")
        opener.open.side_effect = fail_and_stop
        with patch.object(launcher, "build_opener", return_value=opener), patch.object(launcher.time, "sleep"), self.assertRaises(KeyboardInterrupt):
            launcher.wait_ready("http://127.0.0.1:1", [], 20, stopping=stopping)
        opener.open.assert_called_once()

    def test_provisioning_happens_before_halcon_or_server_checks(self) -> None:
        with patch.object(launcher, "initialize_data") as initialize, \
             patch("provision_user.run_interactive", return_value=0) as provision, \
             patch.object(launcher, "check_configuration", side_effect=AssertionError("Must not inspect HALCON")), \
             patch.object(launcher, "launch_services", side_effect=AssertionError("Must not launch services")):
            self.assertEqual(launcher.main(["--provision-user", "owner", "--provision-role", "Superuser"]), 0)
        initialize.assert_called_once()
        provision.assert_called_once_with("owner", "Superuser")

    def test_existing_ready_file_is_not_overwritten_and_owned_children_stop(self) -> None:
        (self.data / "logs").mkdir()
        ready = self.root / "ready.json"; ready.write_text("existing handshake")
        os.environ.update(LENS_DESKTOP_MANAGED="1", LENS_DESKTOP_READY_FILE=str(ready))
        config = self.settings(frontend_enabled=True)
        backend = Mock(); backend.poll.return_value = None
        frontend = Mock(); frontend.poll.return_value = None
        control = MagicMock(record={"instance": "isolated-test"}, stopping=threading.Event())
        with patch.object(launcher, "stop_previous_instances", return_value=False), \
             patch.object(launcher, "ensure_port_available"), patch.object(launcher, "wait_ready"), \
             patch.object(launcher, "LauncherControl", return_value=control), \
             patch.object(launcher.sys, "stdin", io.StringIO("")), \
             patch.object(launcher.subprocess, "Popen", side_effect=[backend, frontend]):
            with self.assertRaises(FileExistsError):
                launcher.launch_services(config, True)
        self.assertEqual(ready.read_text(), "existing handshake")
        backend.stdin.close.assert_called_once()
        backend.terminate.assert_not_called()
        frontend.terminate.assert_called_once()
        backend.wait.assert_called_once(); frontend.wait.assert_called_once()
        control.__exit__.assert_called_once()

    def test_normal_browser_mode_preserves_lifecycle_but_no_browser_flag_prevents_launch(self) -> None:
        (self.data / "logs").mkdir()
        config = self.settings(frontend_enabled=True, frontend_open_browser=True)
        backend = Mock(); backend.poll.return_value = None
        frontend = Mock(); frontend.poll.return_value = None
        stopping = threading.Event(); stopping.set()
        control = MagicMock(record={"instance": "isolated-test"}, stopping=stopping)
        with patch.object(launcher, "stop_previous_instances", return_value=False), \
             patch.object(launcher, "ensure_port_available"), patch.object(launcher, "wait_ready"), \
             patch.object(launcher, "LauncherControl", return_value=control), \
             patch.object(launcher.subprocess, "Popen", side_effect=[backend, frontend]) as spawn, \
             patch.object(launcher.webbrowser, "open") as open_browser:
            self.assertEqual(launcher.launch_services(config, True), 0)
        self.assertEqual(spawn.call_args_list[1].kwargs["env"]["LENS_BROWSER_LIFECYCLE"], "1")
        self.assertEqual(spawn.call_args_list[1].kwargs["stdin"], subprocess.DEVNULL)
        open_browser.assert_not_called()

    def test_outer_stdin_eof_stops_both_services_without_orphans_or_unrelated_kills(self) -> None:
        import socket
        def free_port() -> int:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                return probe.getsockname()[1]
        backend_port = free_port(); frontend_port = free_port()
        while frontend_port == backend_port:
            frontend_port = free_port()
        fake = self.root / "fake_service.py"; fake.write_text(FAKE_SERVICE)
        events = self.root / "events"; events.mkdir()
        ready = self.root / "ready.json"
        environment = dict(os.environ)
        environment.update(APP_HOST="127.0.0.1", APP_PORT=str(backend_port),
                           FRONTEND_ENABLED="true", FRONTEND_HOST="127.0.0.1", FRONTEND_PORT=str(frontend_port),
                           FRONTEND_OPEN_BROWSER="false", HALCON_BRIDGE_LIB="", DSM_ALGO_DIR="",
                           LENS_TEST_EVENTS_DIR=str(events), LENS_TEST_FAKE_SERVICE=str(fake))
        arguments = [sys.executable, "-u", "-c", DRIVER, "--data-dir", str(self.data),
                     "--desktop-managed", "--no-browser", "--ready-file", str(ready)]
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        parent = subprocess.Popen(arguments, cwd=Path(__file__).resolve().parents[1], env=environment,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        child_pids: list[int] = []
        try:
            # Windows hosted runners need extra time for cold Python imports
            # and spawning two services; shutdown remains independently bounded.
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and not ready.exists() and parent.poll() is None:
                time.sleep(.05)
            if not ready.exists():
                if parent.poll() is not None:
                    self.fail("Launcher failed before handshake: " + parent.stdout.read())
                logs = []
                for name in ("launcher", "backend", "frontend"):
                    path = self.data / "logs" / f"{name}.log"
                    if path.exists():
                        logs.append(f"{name}: {path.read_text(encoding='utf-8', errors='replace')[-6000:]}")
                stacks = events / "startup-stacks.log"
                if stacks.exists():
                    logs.append("startup stacks: " + stacks.read_text(encoding="utf-8", errors="replace")[-12000:])
                for path in events.glob("*.json"):
                    logs.append(path.name + ": " + path.read_text())
                self.fail("Launcher did not create its readiness handshake\n" + "\n".join(logs))
            self.assertEqual(json.loads(ready.read_text())["url"], f"http://127.0.0.1:{frontend_port}")
            for name in ("backend", "frontend"):
                record = json.loads((events / f"{name}.json").read_text())
                child_pids.append(record["pid"])
                self.assertTrue(process_running(record["pid"]))
                self.assertEqual(record["port"], backend_port if name == "backend" else frontend_port)
                if name == "frontend":
                    self.assertEqual(record["browser_lifecycle"], "0")
            self.assertIsNotNone(parent.stdin)
            parent.stdin.close(); parent.stdin = None
            output, _ = parent.communicate(timeout=15)
            self.assertEqual(parent.returncode, 0, output)
            self.assertTrue((events / "backend-graceful.txt").exists(), "API child must receive graceful stdin EOF")
            for pid in child_pids:
                self.assertFalse(process_running(pid), f"Owned child {pid} survived launcher exit")
            self.assertIsNone(unrelated.poll(), "Unrelated processes must not be terminated")
        finally:
            if parent.stdin is not None:
                parent.stdin.close(); parent.stdin = None
            if parent.poll() is None:
                try: parent.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    parent.kill(); parent.wait(timeout=5)
            for name in ("backend", "frontend"):
                path = events / f"{name}.json"
                if path.exists():
                    pid = json.loads(path.read_text())["pid"]
                    if process_running(pid):
                        os.kill(pid, signal.SIGTERM)  # Only exact child PIDs from this test's private records.
            if parent.stdout is not None:
                parent.stdout.close()
            unrelated.terminate(); unrelated.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
