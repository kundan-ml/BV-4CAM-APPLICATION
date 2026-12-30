"""Machine-path setup regressions; never load HALCON or read licence contents."""
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import configure_halcon
import halcon_setup
import launcher


class HalconSetupTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="halcon-setup-"))
        self.root = Path(directory).resolve()
        self.stack.enter_context(patch.dict(os.environ, {"LENS_DATA_DIR": str(self.root)}, clear=True))

    def installation(self, name="runtime"):
        root = self.root / name
        folder = root / "bin/x64-win64"
        folder.mkdir(parents=True)
        for dll in ("halcon.dll", "halconcpp.dll", "hdevenginecpp.dll"):
            (folder / dll).write_bytes(b"test runtime placeholder, never load")
        return root

    def test_save_preserves_config_and_applies_saved_paths(self):
        runtime = self.installation()
        licence = self.root / "authorised.dat"
        licence.write_bytes(b"test fixture, not a real licence")
        config = self.root / "config.json"
        config.write_text('{"app_port": 8123}')
        before = licence.read_bytes()
        halcon_setup.save_setup(str(runtime), str(licence))
        self.assertEqual(config.read_text(), '{"app_port": 8123}')
        self.assertEqual(licence.read_bytes(), before)
        with patch.dict(os.environ, {"HALCON_ROOT": "", "HALCONROOT": "", "HALCON_LICENSE_FILE": ""}):
            halcon_setup.apply_saved_setup()
            self.assertEqual(os.environ["HALCONROOT"], str(runtime))
            self.assertEqual(os.environ["HALCON_LICENSE_FILE"], str(licence))

    def test_saved_popup_selection_wins_over_an_older_installed_runtime(self):
        runtime = self.installation()
        os.environ.update(HALCON_ROOT=str(self.root / "missing"), HALCONROOT=str(runtime))
        halcon_setup.apply_saved_setup()
        self.assertEqual(os.environ["HALCON_ROOT"], str(runtime))
        other = self.installation("new-runtime")
        licence = self.root / "new.dat"
        licence.write_bytes(b"fixture")
        halcon_setup.save_setup(str(other), str(licence))
        os.environ.update(HALCON_ROOT=str(runtime), HALCONROOT=str(runtime))
        os.environ["HALCONARCH"] = "x86sse2-win32"
        halcon_setup.apply_saved_setup()
        self.assertEqual(os.environ["HALCONROOT"], str(other))
        self.assertEqual(os.environ["HALCON_ROOT"], str(other))
        self.assertEqual(os.environ["HALCON_LICENSE_FILE"], str(licence))
        self.assertEqual(os.environ["HALCONARCH"], "x64-win64")

    def test_missing_saved_files_fall_back_to_valid_machine_environment(self):
        runtime = self.installation()
        licence = self.root / "installed.dat"
        licence.write_bytes(b"fixture")
        (self.root / "halcon-setup.json").write_text(json.dumps({
            "halcon_root": str(self.root / "moved-runtime"),
            "halcon_license_file": str(self.root / "missing.dat"),
        }))
        os.environ.update(HALCON_ROOT=str(runtime), HALCON_LICENSE_FILE=str(licence))
        halcon_setup.apply_saved_setup()
        self.assertEqual(os.environ["HALCONROOT"], str(runtime))
        self.assertEqual(os.environ["HALCON_LICENSE_FILE"], str(licence))

    def test_non_path_saved_values_do_not_break_environment_fallback(self):
        runtime = self.installation()
        (self.root / "halcon-setup.json").write_text('{"halcon_root": [], "halcon_license_file": {}}')
        os.environ["HALCONROOT"] = str(runtime)
        halcon_setup.apply_saved_setup()
        self.assertEqual(os.environ["HALCON_ROOT"], str(runtime))

    def test_packaged_halcon_is_used_only_without_an_explicit_runtime(self):
        from app.core.config import Settings

        if os.name == "nt":
            bundled = self.installation("halcon/runtime")
        else:
            bundled = self.root / "halcon/runtime"
            libraries = bundled / "lib/x64-linux"
            libraries.mkdir(parents=True)
            for name in ("libhalcon", "libhalconcpp", "libhdevenginecpp"):
                (libraries / f"{name}.so.26.05.0").touch()
        self.assertEqual(Settings().halcon_root_path, bundled)
        with patch.dict(os.environ, {"HALCONROOT": str(self.root / "missing-runtime")}):
            self.assertEqual(Settings().halcon_root_path, bundled)
        explicit = bundled.rename(self.root / "explicit")
        self.assertEqual(Settings(halcon_root=str(explicit)).halcon_root_path, explicit)
        with patch.dict(os.environ, {"HALCONROOT": str(explicit)}):
            self.assertEqual(Settings().halcon_root_path, explicit)
        self.assertIsNone(Settings().license_path)

    def test_missing_inputs_are_not_saved(self):
        with self.assertRaises(ValueError):
            halcon_setup.save_setup(str(self.root), str(self.root / "missing.dat"))
        runtime = self.installation()
        with self.assertRaises(ValueError):
            halcon_setup.save_setup(str(runtime), str(self.root / "missing.dat"))
        self.assertFalse((self.root / "halcon-setup.json").exists())

    def test_cancel_removes_wait_marker_without_saving(self):
        ready = self.root / "ready.json"
        os.environ["LENS_DESKTOP_READY_FILE"] = str(ready)
        def cancel(*args, **kwargs):
            self.assertTrue(Path(str(ready) + ".setup").exists())
            self.assertIn("#2042", json.loads(kwargs["input"])["details"])
            return SimpleNamespace(stdout="")
        with patch.object(halcon_setup, "os", SimpleNamespace(name="nt", environ=os.environ)), patch.object(halcon_setup.subprocess, "run", side_effect=cancel):
            self.assertFalse(halcon_setup.request_setup(SimpleNamespace(halcon_root_path=None, license_path=None),
                                                       "HALCON error #2042: Feature has expired"))
        self.assertFalse(Path(str(ready) + ".setup").exists())
        self.assertFalse((self.root / "halcon-setup.json").exists())

    def test_linux_versioned_runtime_and_saved_architecture(self):
        runtime = self.root / "linux-runtime"
        folder = runtime / "lib/x64-linux"
        folder.mkdir(parents=True)
        for name in ("libhalcon", "libhalconcpp", "libhdevenginecpp"):
            (folder / (name + ".so.26.05.0")).write_bytes(b"fixture")
        licence = self.root / "replacement.dat"
        licence.write_bytes(b"fixture")
        halcon_setup.save_setup(str(runtime), str(licence))
        self.assertEqual(os.environ["HALCONARCH"], "x64-linux")

    def test_linux_recovery_uses_dialog_and_cleans_marker(self):
        ready = self.root / "ready.json"
        os.environ["LENS_DESKTOP_READY_FILE"] = str(ready)
        with patch.object(halcon_setup, "os", SimpleNamespace(name="posix", environ=os.environ)), patch.object(halcon_setup, "tkinter_setup", return_value=False) as dialog:
            self.assertFalse(halcon_setup.request_setup(SimpleNamespace(halcon_root_path=None, license_path=None), "HALCON #2042 expired"))
        self.assertIn("#2042", dialog.call_args.args[2])
        self.assertFalse(Path(str(ready) + ".setup").exists())

    def test_health_failure_preserves_halcon_expiry_reason(self):
        response = Mock()
        response.status = 200
        response.read.return_value = b'{"halcon_ready":false,"halcon_error":"HALCON error #2042: Feature has expired"}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(launcher, "build_opener", return_value=opener):
            with self.assertLogs(launcher.LOG, level="ERROR") as logged:
                with self.assertRaisesRegex(launcher.HalconSetupError, "#2042"):
                    launcher.wait_ready("http://127.0.0.1:8000/api/v1/health", [], 2, require_halcon=True)
            self.assertIn("#2042", "\n".join(logged.output))

    def test_windows_startup_retries_fresh_services_after_expired_licence(self):
        runtime = self.installation()
        licence = self.root / "replacement.dat"
        licence.write_bytes(b"fixture")
        def choose(config, details):
            self.assertIn("#2042", details)
            halcon_setup.save_setup(str(runtime), str(licence))
            return True
        with patch.object(launcher, "os", SimpleNamespace(name="nt", environ=os.environ)), \
             patch.object(launcher, "initialize_data", return_value=self.root), \
             patch.object(launcher, "check_configuration", return_value=[]), \
             patch.object(halcon_setup, "request_setup", side_effect=choose) as dialog, \
             patch.object(launcher, "launch_services", side_effect=[launcher.HalconSetupError("#2042 expired"), 0]) as launch:
            self.assertEqual(launcher.main(["--desktop-managed", "--no-browser"]), 0)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(dialog.call_count, 1)
        self.assertEqual(launch.call_args.args[0].license_path, licence)
        self.assertEqual(launch.call_args.args[0].halcon_root_path, runtime)

    def test_windows_cancel_stops_without_starting_services(self):
        with patch.object(launcher, "os", SimpleNamespace(name="nt", environ=os.environ)), \
             patch.object(launcher, "initialize_data", return_value=self.root), \
             patch.object(launcher, "check_configuration", return_value=["HALCON root missing"]), \
             patch.object(halcon_setup, "request_setup", return_value=False), \
             patch.object(launcher, "launch_services") as launch:
            self.assertEqual(launcher.main(["--no-browser"]), 1)
        launch.assert_not_called()

    def test_unset_installation_and_licence_paths_are_both_reported(self):
        errors = halcon_setup.configuration_errors(SimpleNamespace(halcon_root_path=None, license_path=None))
        self.assertEqual(len(errors), 2)
        self.assertIn("installation path is not set", errors[0])
        self.assertIn("licence file path is not set", errors[1])

    def test_invalid_paths_and_directory_instead_of_licence_are_rejected(self):
        errors = halcon_setup.configuration_errors(SimpleNamespace(halcon_root_path=self.root, license_path=self.root))
        self.assertEqual(len(errors), 2)

    def test_file_metadata_does_not_guess_licence_expiry(self):
        runtime = self.installation()
        licence = self.root / "expired-2020.dat"
        licence.write_bytes(b"not a real licence")
        self.assertEqual(halcon_setup.configuration_errors(SimpleNamespace(halcon_root_path=runtime, license_path=licence)), [])
        self.assertIn("renewed", halcon_setup.setup_message("HALCON error #2042: Feature has expired"))

    def test_source_setup_cancel_is_explicit_without_launching_backend(self):
        output = io.StringIO()
        with patch.object(halcon_setup, "request_setup", return_value=False) as dialog, redirect_stdout(output):
            self.assertEqual(configure_halcon.main([]), 2)
        self.assertTrue(json.loads(output.getvalue())["cancelled"])
        self.assertIn("path is not set", dialog.call_args.args[1])

    def test_source_setup_returns_new_paths_after_selection(self):
        runtime = self.installation()
        licence = self.root / "renewed.dat"
        licence.write_bytes(b"fixture")
        def choose(config, details):
            halcon_setup.save_setup(str(runtime), str(licence))
            return True
        output = io.StringIO()
        with patch.object(halcon_setup, "request_setup", side_effect=choose), redirect_stdout(output):
            self.assertEqual(configure_halcon.main([]), 0)
        values = json.loads(output.getvalue())
        self.assertEqual(values["halcon_root"], str(runtime))
        self.assertEqual(values["halcon_license_file"], str(licence))

    def test_existing_file_still_prompts_when_native_health_reports_expiry(self):
        runtime = self.installation()
        licence = self.root / "existing.dat"
        licence.write_bytes(b"fixture")
        halcon_setup.save_setup(str(runtime), str(licence))
        with patch.object(halcon_setup, "request_setup", return_value=False) as dialog, redirect_stdout(io.StringIO()):
            self.assertEqual(configure_halcon.main(["--reason", "HALCON error #2042: Feature has expired"]), 2)
        self.assertIn("#2042", dialog.call_args.args[1])
