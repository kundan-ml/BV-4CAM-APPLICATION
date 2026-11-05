"""Only disposable workspace processes are terminated by these tests."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "bv_development_processes",
    Path(__file__).resolve().parents[2] / "scripts/development_processes.py",
)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)
Process = cleanup.Process


class DevelopmentProcessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="development-restart-")
        self.root = Path(self.temporary.name).resolve()
        self.children: list[subprocess.Popen] = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        self.temporary.cleanup()

    def launcher(self, pid=800001, mode="browser"):
        return Process(
            pid,
            1,
            "start-1",
            (sys.executable, str(self.root / "scripts/develop.py"), mode),
            self.root,
        )

    def test_ownership_includes_service_children_but_excludes_chrome_and_other_workspaces(
        self,
    ):
        root = self.launcher()
        child = Process(
            800002,
            root.pid,
            "start-2",
            ("cargo", "tauri", "dev"),
            self.root / "DESKTOP",
        )
        chrome = Process(
            800003,
            root.pid,
            "start-3",
            ("/opt/google/chrome/chrome", "http://localhost:3000"),
            self.root,
        )
        chrome_child = Process(
            800004, chrome.pid, "start-4", ("chrome", "--type=renderer"), self.root
        )
        other = Process(
            800005,
            1,
            "start-5",
            (sys.executable, "-m", "uvicorn", "app.main:app"),
            self.root / "different-checkout/BACKEND",
        )
        snapshot = {p.pid: p for p in (root, child, chrome, chrome_child, other)}
        self.assertEqual(
            set(cleanup.owned_processes(snapshot, self.root)), {root.pid, child.pid}
        )

    def test_orphaned_next_and_uvicorn_are_identified_by_exact_workspace(self):
        frontend = self.root / "FRONTEND/NEW"
        next_server = Process(800006, 1, "a", ("next-server (v15.5.9)",), frontend)
        uvicorn = Process(
            800007,
            1,
            "b",
            (sys.executable, "-m", "uvicorn", "app.main:app"),
            self.root / "BACKEND",
        )
        unrelated = next_server._replace(
            pid=800008, cwd=self.root / "another/FRONTEND/NEW"
        )
        node = Process(
            800009,
            1,
            "c",
            ("node", str(frontend / "node_modules/next/dist/bin/next"), "dev"),
            None,
        )
        selected = cleanup.owned_processes(
            {p.pid: p for p in (next_server, uvicorn, unrelated, node)}, self.root
        )
        self.assertEqual(set(selected), {next_server.pid, uvicorn.pid, node.pid})

    def test_setup_check_and_embedded_script_text_are_not_server_launchers(self):
        self.assertFalse(cleanup.is_launcher(self.launcher(mode="setup"), self.root))
        self.assertFalse(cleanup.is_launcher(self.launcher(mode="check"), self.root))
        embedded = self.launcher()._replace(
            command=(sys.executable, "-c", str(self.root / "scripts/develop.py"))
        )
        self.assertFalse(cleanup.is_launcher(embedded, self.root))

    @unittest.skipIf(os.name == "nt", "Linux process identity check")
    def test_recycled_pid_is_not_signalled(self):
        original = self.launcher()
        with (
            patch.object(cleanup.os, "pidfd_open", return_value=99, create=True),
            patch.object(cleanup.os, "close"),
            patch.object(
                cleanup,
                "_linux_process",
                return_value=original._replace(started="different-start"),
            ),
            patch.object(
                cleanup.signal, "pidfd_send_signal", create=True
            ) as pidfd_signal,
            patch.object(cleanup.os, "kill") as kill,
        ):
            cleanup._signal(original)
        pidfd_signal.assert_not_called()
        kill.assert_not_called()

    def wait_file(self, path):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                return json.loads(path.read_text())
            except (OSError, ValueError):
                time.sleep(0.02)
        self.fail("Disposable server did not become ready")

    @unittest.skipIf(os.name == "nt", "Live /proc integration on Linux")
    def test_real_orphaned_backend_stops_while_unrelated_listener_stays_alive(self):
        backend = self.root / "BACKEND"
        backend.mkdir()
        ready = backend / "ready.json"
        # This temporary uvicorn module is a tiny socket fixture, not an
        # application server and never imports HALCON or the user's database.
        (backend / "uvicorn.py").write_text(
            "import json,socket,time\n"
            "from pathlib import Path\n"
            "s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen()\n"
            "Path('ready.json').write_text(json.dumps({'port':s.getsockname()[1]}))\n"
            "time.sleep(60)\n"
        )
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app"],
            cwd=backend,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.children.append(server)
        port = self.wait_file(ready)["port"]
        with socket.socket() as unrelated:
            unrelated.bind(("127.0.0.1", 0))
            unrelated.listen()
            untouched_port = unrelated.getsockname()[1]
            self.assertGreater(
                cleanup.stop_previous_development(self.root, timeout=2), 0
            )
            server.wait(timeout=3)
            with socket.create_connection(("127.0.0.1", untouched_port), timeout=1):
                pass
        with socket.socket() as released:
            released.bind(("127.0.0.1", port))

    @unittest.skipIf(os.name == "nt", "Live /proc integration on Linux")
    def test_real_old_launcher_and_child_are_stopped_before_replacement(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "develop.py").write_text(
            "import json,os,subprocess,sys,time\n"
            "from pathlib import Path\n"
            "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
            "Path('ready.json').write_text(json.dumps({'pid':os.getpid(),'child':child.pid}))\n"
            "try: time.sleep(60)\n"
            "except KeyboardInterrupt: pass\n"
            "finally:\n"
            " child.terminate(); child.wait()\n"
        )
        launcher = subprocess.Popen(
            [sys.executable, str(scripts / "develop.py"), "browser"],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.children.append(launcher)
        ready = self.wait_file(self.root / "ready.json")
        self.assertGreater(cleanup.stop_previous_development(self.root, timeout=2), 0)
        launcher.wait(timeout=3)
        self.assertIsNone(cleanup._linux_process(ready["child"]))
        self.assertEqual(cleanup.stop_previous_development(self.root, timeout=1), 0)


if __name__ == "__main__":
    unittest.main()
