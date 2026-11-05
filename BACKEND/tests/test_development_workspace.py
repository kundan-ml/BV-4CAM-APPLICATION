"""Development tooling is portable and does not change release behavior."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("bv_develop", Path(__file__).resolve().parents[2] / "scripts/develop.py")
develop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(develop)


class DevelopmentWorkspaceTests(unittest.TestCase):
    def test_private_data_is_seeded_without_overwriting_customization(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "folder with spaces"
            develop.initialize_data(directory)
            settings = develop.read_object(directory / "config.json")
            self.assertTrue(Path(settings["halcon_bridge_lib"]).is_file())
            self.assertTrue(Path(settings["dsm_algo_dir"]).is_dir())
            custom = directory / "ui-preferences.json"
            custom.write_text('{"theme":"graphite"}')
            (directory / "config.json").write_text('{"app_port":8765}')
            develop.initialize_data(directory)
            self.assertEqual(develop.read_object(custom), {"theme": "graphite"})
            self.assertEqual(develop.read_object(directory / "config.json"), {"app_port": 8765})

    def test_environment_uses_owned_ports_paths_and_no_launcher_control(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"LENS_DESKTOP_MANAGED": "1", "LENS_LAUNCHER_CONTROL": "private", "LENS_DESKTOP_READY_FILE": "private", "LENS_PORTABLE_BUILD": "1"}):
            directory = Path(temporary)
            (directory / "config.json").write_text(json.dumps({"halcon_root": "runtime"}))
            before = dict(os.environ)
            env = develop.development_environment(directory, Path("/node"), 18000, 13000)
            self.assertEqual(dict(os.environ), before)
            self.assertEqual(env["LENS_DESKTOP_MANAGED"], "0")
            self.assertNotIn("LENS_LAUNCHER_CONTROL", env)
            self.assertNotIn("LENS_DESKTOP_READY_FILE", env)
            self.assertNotIn("LENS_PORTABLE_BUILD", env)
            self.assertEqual(env["BACKEND_API_URL"], "http://127.0.0.1:18000/api/v1")
            self.assertEqual(env["LENS_BACKEND_WS_URL"], "ws://127.0.0.1:18000/api/v1")
            self.assertEqual(env["HALCONROOT"], str(directory / "runtime"))
            self.assertEqual(Path(env["TMPDIR"]), directory / "tmp")
            self.assertEqual(Path(env["LENS_UI_CONFIG_FILE"]), directory / "ui-preferences.json")
            self.assertEqual(env["NEXT_DIST_DIR"], ".next-development")

    def test_busy_port_is_reported_without_stopping_any_service(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(ValueError, "No unrelated service was stopped"):
                develop.assert_free_port(listener.getsockname()[1])

    def test_failed_child_does_not_wait_for_an_unrelated_service(self):
        child = Mock()
        child.poll.return_value = 7
        child.returncode = 7
        with self.assertRaisesRegex(RuntimeError, "Service exited"):
            develop.wait_ready("http://127.0.0.1:1", child, timeout=1)

    @unittest.skipIf(os.name == "nt", "POSIX reusable socket semantics")
    def test_closed_http_connections_do_not_make_a_released_port_look_busy(self):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port)) as client:
                connection, _ = listener.accept()
                connection.close()  # Server actively closes, leaving TIME_WAIT.
                self.assertEqual(client.recv(1), b"")
        develop.assert_free_port(port)

    def test_only_one_development_session_can_own_a_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "session.lock"
            first, second = develop.WorkspaceSession(path), develop.WorkspaceSession(path)
            try:
                first.acquire()
                with self.assertRaisesRegex(RuntimeError, "already has a running"):
                    second.acquire()
            finally:
                first.close()
            second.acquire()
            second.close()
            second.close()
            self.assertTrue(path.is_file(), "A stale file must not prevent a new OS lock")

    def test_expired_runtime_is_stopped_before_prompt_and_fresh_retry(self):
        first, second = Mock(), Mock()
        events = []
        def prompt(reason):
            self.assertIn("#2042", reason)
            events.append("prompt")
            return True
        with patch.object(develop, "wait_ready", side_effect=[{"halcon_ready": False, "halcon_error": "HALCON #2042 expired"}, {"halcon_ready": True}]), patch.object(develop, "stop_owned", side_effect=lambda child: events.append("stopped")) as stop:
            start = Mock(side_effect=[first, second])
            self.assertIs(develop.start_halcon_backend(start, prompt, "http://127.0.0.1:8000"), second)
        stop.assert_called_once_with(first)
        self.assertEqual(events, ["stopped", "prompt"])
        self.assertEqual(start.call_count, 2)

    def test_cancelled_repair_returns_no_backend_and_does_not_retry(self):
        child = Mock()
        start, prompt = Mock(return_value=child), Mock(return_value=False)
        with patch.object(develop, "wait_ready", return_value={"halcon_ready": False}), patch.object(develop, "stop_owned") as stop:
            self.assertIsNone(develop.start_halcon_backend(start, prompt, "http://127.0.0.1:8000"))
        stop.assert_called_once_with(child)
        start.assert_called_once()

    def test_healthy_backend_never_prompts(self):
        child, prompt = Mock(), Mock()
        with patch.object(develop, "wait_ready", return_value={"halcon_ready": True}), patch.object(develop, "stop_owned") as stop:
            self.assertIs(develop.start_halcon_backend(lambda: child, prompt, "http://127.0.0.1:8000"), child)
        prompt.assert_not_called()
        stop.assert_not_called()

    def test_ml_only_ready_backend_does_not_request_a_halcon_licence(self):
        child, prompt = Mock(), Mock()
        with patch.object(develop, "wait_ready", return_value={"halcon_ready": False, "inspection_model_type": "ml", "inspection_ready": True}), patch.object(develop, "stop_owned") as stop:
            self.assertIs(develop.start_halcon_backend(lambda: child, prompt, "http://127.0.0.1:8000"), child)
        prompt.assert_not_called()
        stop.assert_not_called()

    def test_missing_ml_runtime_is_not_misreported_as_a_halcon_licence_error(self):
        child, prompt = Mock(), Mock()
        with patch.object(develop, "wait_ready", return_value={"halcon_ready": False, "inspection_model_type": "ml", "inspection_ready": False, "inspection_error": "ML model missing"}), patch.object(develop, "stop_owned") as stop:
            with self.assertRaisesRegex(RuntimeError, "ML model missing"):
                develop.start_halcon_backend(lambda: child, prompt, "http://127.0.0.1:8000")
        prompt.assert_not_called()
        stop.assert_called_once_with(child)

    def test_ui_only_preview_is_explicit_and_does_not_fake_halcon_readiness(self):
        child, prompt = Mock(), Mock()
        with patch.object(develop, "wait_ready", return_value={"halcon_ready": False, "halcon_error": "#2042 expired"}), patch.object(develop, "stop_owned") as stop:
            self.assertIs(develop.start_halcon_backend(lambda: child, prompt, "http://127.0.0.1:8000", ui_only=True), child)
        prompt.assert_not_called()
        stop.assert_not_called()

    def test_gui_selection_overrides_stale_environment_immediately(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"HALCON_ROOT": "old-runtime", "HALCON_LICENSE_FILE": "old.dat"}):
            directory = Path(temporary)
            selected = {"halcon_root": str(directory / "new-runtime"), "halcon_license_file": str(directory / "new.dat")}
            env = develop.development_environment(directory, Path("/node"), 18000, 13000, selected)
            self.assertEqual(env["HALCONROOT"], selected["halcon_root"])
            self.assertEqual(env["HALCON_LICENSE_FILE"], selected["halcon_license_file"])
            self.assertIn("new-runtime", env["PATH" if os.name == "nt" else "LD_LIBRARY_PATH"])
