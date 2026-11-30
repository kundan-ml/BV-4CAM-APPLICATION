"""Portable settings/launcher checks; never import the API or load HALCON."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
import signal
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core.config import Settings
from app.core import runtime_paths
import launcher


class PortableRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="lens-portable-runtime-")
        self.root = Path(self.temporary.name).resolve()
        self.data = self.root / "data"
        self.data.mkdir()
        self.patches = ExitStack()
        environment = {"LENS_DATA_DIR": str(self.data)}
        if os.name == "nt":
            # Windows needs these paths to initialize sockets in child processes.
            environment.update({
                key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ
            })
        self.patches.enter_context(patch.dict(os.environ, environment, clear=True))

    def tearDown(self) -> None:
        self.patches.close()
        self.temporary.cleanup()

    def settings(self, **overrides) -> Settings:
        return Settings(_env_file=None, **overrides)

    def test_json_env_and_explicit_settings_priority(self) -> None:
        (self.data / "config.json").write_text(json.dumps({"APP_PORT": 18100, "storage_root": "history"}))
        env = self.data / ".env"
        env.write_text("APP_PORT=18101\n", encoding="utf-8-sig")
        self.assertEqual(Settings(_env_file=env).app_port, 18101)
        self.assertEqual(self.settings().app_port, 18100)
        with patch.dict(os.environ, {"APP_PORT": "18102"}):
            self.assertEqual(Settings(_env_file=env).app_port, 18102)
            self.assertEqual(Settings(_env_file=env, app_port=18103).app_port, 18103)
        self.assertEqual(self.settings().storage_path, self.data / "history")

    def test_paths_are_independent_of_working_directory_and_bundle(self) -> None:
        original = Path.cwd()
        try:
            os.chdir(self.root)
            config = self.settings(halcon_root="halcon/runtime", halcon_license_file="halcon/licenses/current.dat", dsm_algo_dir="halcon/algorithms")
            self.assertEqual(config.halcon_root_path, self.data / "halcon/runtime")
            self.assertEqual(config.license_path, self.data / "halcon/licenses/current.dat")
            self.assertEqual(config.algorithm_path, self.data / "halcon/algorithms")
            self.assertEqual(config.default_dataset_path, self.data / "images")
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(self.root / "LensInspection")):
                self.assertEqual(runtime_paths.application_root(), self.root)
                self.assertEqual(config.storage_path, self.data / "storage")
        finally:
            os.chdir(original)

    def test_json_is_validated_and_missing_explicit_file_does_not_silently_reset(self) -> None:
        file = self.data / "config.json"
        for content in ("{", "[]", '{"app_port":70000}'):
            file.write_text(content)
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.settings()
        with patch.dict(os.environ, {"LENS_CONFIG_FILE": str(self.root / "missing.json")}):
            with self.assertRaisesRegex(ValueError, "does not exist"):
                self.settings()

    def test_receiving_pc_halcon_environment_overrides_old_build_path(self) -> None:
        config = self.settings(halcon_root="old-build-pc/halcon")
        with patch.dict(os.environ, {"HALCONROOT": str(self.root / "installed-halcon")}):
            self.assertEqual(config.halcon_root_path, self.root / "installed-halcon")
            backend = launcher.backend_environment(config)
            self.assertEqual(backend["HALCONROOT"], str(self.root / "installed-halcon"))
            with patch.dict(os.environ, {"HALCON_ROOT": str(self.root / "explicit-halcon")}):
                self.assertEqual(config.halcon_root_path, self.root / "explicit-halcon")

    def test_local_license_discovery_and_explicit_override(self) -> None:
        folder = self.data / "halcon/licenses"
        folder.mkdir(parents=True)
        local = folder / "lisance.dat"
        local.touch()
        self.assertEqual(self.settings().license_path, local)
        with patch.dict(os.environ, {"HALCON_LICENSE_FILE": "external.dat"}):
            self.assertEqual(self.settings().license_path, self.data / "external.dat")
        (folder / "other.dat").touch()
        with self.assertRaisesRegex(ValueError, "Multiple HALCON licenses"):
            _ = self.settings().license_path
        (folder / "license.dat").touch()
        self.assertEqual(self.settings().license_path, folder / "license.dat")

    def test_portable_paths_expand_environment_and_follow_moved_data(self) -> None:
        with patch.dict(os.environ, {"TEST_HALCON_HOME": str(self.root / "installed-halcon")}):
            config = self.settings(halcon_root="$TEST_HALCON_HOME", halcon_bridge_lib="halcon/bridge.dll",
                                   halcon_license_file="halcon/licenses/current.dat", dsm_algo_dir="halcon/algorithms")
            self.assertEqual(config.halcon_root_path, self.root / "installed-halcon")
            moved = self.root / "different-pc" / "data"
            with patch.dict(os.environ, {"LENS_DATA_DIR": str(moved)}):
                self.assertEqual(config.halcon_bridge_path, moved / "halcon/bridge.dll")
                self.assertEqual(config.license_path, moved / "halcon/licenses/current.dat")
                self.assertEqual(config.algorithm_path, moved / "halcon/algorithms")
                self.assertEqual(config.storage_path, moved / "storage")

    def test_license_can_use_native_halcon_discovery(self) -> None:
        self.assertIsNone(self.settings(halcon_license_file="").license_path)

    def test_single_file_bridge_autodetection_and_init_preserves_configuration(self) -> None:
        filename = "lens_halcon_dsm_bridge.dll" if os.name == "nt" else "liblens_halcon_dsm_bridge.so"
        library = self.data / filename
        library.touch()
        self.assertEqual(self.settings().halcon_bridge_path, library)
        config = self.data / "config.json"
        config.write_text('{"app_port":18100}')
        before = config.read_bytes()
        launcher.initialize_data()
        launcher.initialize_data()
        self.assertEqual(config.read_bytes(), before)

    def test_backend_native_loader_and_node_runtime_env_use_configured_ports(self) -> None:
        runtime = self.data / "halcon/runtime"
        architecture = "x64-win64" if os.name == "nt" else "x64-linux"
        (runtime / "lib" / architecture).mkdir(parents=True)
        (runtime / "bin" / architecture).mkdir(parents=True)
        config = self.settings(app_port=18100, frontend_port=18101, halcon_root="halcon/runtime", halcon_arch=architecture)
        backend = launcher.backend_environment(config)
        search = backend["PATH" if os.name == "nt" else "LD_LIBRARY_PATH"]
        self.assertIn(str(runtime / "lib" / architecture), search)
        self.assertEqual(backend["LENS_MANAGED_CHILD"], "1")
        frontend = launcher.frontend_environment(config)
        self.assertEqual(frontend["BACKEND_API_URL"], "http://127.0.0.1:18100/api/v1")
        self.assertEqual(frontend["LENS_BACKEND_WS_URL"], frontend["BACKEND_API_URL"])
        self.assertEqual(frontend["PORT"], "18101")
        self.assertEqual(frontend["LENS_UI_CONFIG_FILE"], str(self.data / "ui-preferences.json"))

    def test_freezer_library_paths_are_not_injected_into_node(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux dynamic loader isolation")
        with patch.object(sys, "frozen", True, create=True), patch.dict(os.environ, {"LD_LIBRARY_PATH": "/tmp/_MEI/private", "LD_LIBRARY_PATH_ORIG": "/installed/libs"}):
            self.assertEqual(launcher.clean_child_environment()["LD_LIBRARY_PATH"], "/installed/libs")

    def test_failed_frontend_start_gracefully_stops_only_managed_backend(self) -> None:
        (self.data / "logs").mkdir()
        config = self.settings(frontend_enabled=True)
        process = Mock()
        process.poll.return_value = None
        with patch.object(launcher, "ensure_port_available"), patch.object(launcher, "wait_ready"), \
             patch("app.core.launcher_control.registry_directory", return_value=self.data / "instances"), \
             patch.object(launcher.subprocess, "Popen", side_effect=[process, OSError("Node failed")]):
            with self.assertRaisesRegex(OSError, "Node failed"):
                launcher.launch_services(config, True)
        process.stdin.close.assert_called_once()
        process.wait.assert_called_once()
        process.terminate.assert_not_called()

    def test_backend_only_config_check_never_starts_a_server(self) -> None:
        env = dict(os.environ)
        env.update({"HALCON_BRIDGE_LIB": "", "FRONTEND_ENABLED": "true"})
        command = [sys.executable, str(runtime_paths.SOURCE_ROOT / "portable.py"), "--data-dir", str(self.data), "--backend-only", "--check-config"]
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["errors"], [])
        self.assertFalse((self.data / "storage").exists())

    def test_backend_keyboard_interrupt_is_a_clean_shutdown(self) -> None:
        server = Mock(started=True)
        server.run.side_effect = KeyboardInterrupt
        with patch("uvicorn.Server", return_value=server):
            self.assertEqual(launcher.serve_backend(self.settings()), 0)
            server.run.assert_called_once_with()
            server.run.side_effect = RuntimeError("backend failed")
            with self.assertRaisesRegex(RuntimeError, "backend failed"):
                launcher.serve_backend(self.settings())

    def test_windows_backend_preloads_numpy_before_reading_shutdown_pipe(self) -> None:
        server = Mock(started=True)
        events = Mock()
        managed_windows = SimpleNamespace(name="nt", environ={"LENS_MANAGED_CHILD": "1"})
        config = self.settings()
        with (
            patch("uvicorn.Server", return_value=server),
            patch.object(launcher, "os", managed_windows),
            patch.object(launcher.importlib, "import_module", events.load_numpy),
            patch.object(launcher.threading, "Thread", return_value=events.shutdown_reader),
        ):
            self.assertEqual(launcher.serve_backend(config), 0)
        self.assertEqual(events.mock_calls, [
            unittest.mock.call.load_numpy("numpy"),
            unittest.mock.call.shutdown_reader.start(),
        ])

    def test_signal_handlers_restore_after_graceful_cleanup(self) -> None:
        original = signal.getsignal(signal.SIGTERM)
        with launcher.shutdown_signals():
            handler = signal.getsignal(signal.SIGTERM)
            self.assertNotEqual(handler, original)
            with self.assertRaises(KeyboardInterrupt):
                handler(signal.SIGTERM, None)
        self.assertEqual(signal.getsignal(signal.SIGTERM), original)

    def test_port_probe_rejects_an_existing_listener(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                launcher.ensure_port_available("127.0.0.1", listener.getsockname()[1])

    def test_backend_defaults_to_automatic_on_a_new_process(self) -> None:
        result = subprocess.run([sys.executable, "-c",
                                 "from app.services.system_state import MODE; print(MODE)"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "AUTO")

    def test_unlicensed_health_never_counts_as_ready(self) -> None:
        response = Mock(status=200)
        response.read.return_value = b'{"ok":true,"halcon_ready":false}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(launcher, "build_opener", return_value=opener):
            # This error is the expected negative-test result, not a CI
            # runtime/licence failure. Capture and verify it explicitly.
            with self.assertLogs(launcher.LOG, level="ERROR") as logged:
                with self.assertRaises(launcher.HalconSetupError):
                    launcher.wait_ready("http://localhost/health", [], 1, require_halcon=True)
            self.assertIn("HALCON startup health check failed", "\n".join(logged.output))

    @unittest.skipUnless(os.name == "nt", "Windows startup error dialog")
    def test_windows_halcon_error_dialog_has_actionable_message(self) -> None:
        with patch.object(launcher.ctypes.windll.user32, "MessageBoxW") as dialog:
            launcher.show_halcon_setup_error("HALCON runtime DLL is missing")
        self.assertIn("Please Install HALCON", dialog.call_args.args[1])
        self.assertIn("valid license", dialog.call_args.args[1])

    @unittest.skipUnless(os.name == "nt", "Windows runtime validation")
    def test_incomplete_halcon_installation_is_rejected(self) -> None:
        bridge = self.data / "lens_halcon_dsm_bridge.dll"
        bridge.touch()
        config = self.settings(frontend_enabled=False, halcon_root="incomplete-runtime")
        errors = launcher.check_configuration(config)
        self.assertTrue(any("HALCON runtime DLL is missing" in error for error in errors))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux TIME_WAIT restart regression")
    def test_port_probe_allows_immediate_restart_after_server_connection_closes(self) -> None:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            address = listener.getsockname()
            listener.listen()
            with socket.create_connection(address, timeout=2) as client:
                connection, _ = listener.accept()
                connection.close()  # Active close leaves the server in TIME_WAIT.
                self.assertEqual(client.recv(1), b"")
        launcher.ensure_port_available(*address)


if __name__ == "__main__":
    unittest.main()
