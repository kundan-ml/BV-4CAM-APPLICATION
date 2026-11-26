"""Native startup phase reporting with mocked exports, never a real DLL/licence."""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.engines import native_halcon
from app.engines.native_halcon import NativeDsmHalconBridge


class NativeBridgeProgressTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        extension = ".dll" if os.name == "nt" else ".so"
        self.library = Path(temporary) / ("fixture_bridge" + extension)
        self.library.touch()
        # No saved machine configuration, runtime path or licence is consulted.
        self.stack.enter_context(
            patch(
                "app.engines.native_halcon.settings",
                SimpleNamespace(
                    halcon_arch="x64-win64" if os.name == "nt" else "x64-linux",
                    halcon_root_path=None,
                    license_path=None,
                    algorithm_path=None,
                ),
            )
        )
        self.stack.enter_context(patch.dict(os.environ, {}))
        self.stack.enter_context(
            patch.object(NativeDsmHalconBridge, "_add_dll_directory")
        )
        self.health = {"ready": True}
        self.exports = SimpleNamespace(
            inspect_lens_quad_json=Mock(),
            bridge_version=Mock(return_value=b"fixture-native-version"),
            bridge_health_json=Mock(side_effect=self.health_reply),
        )
        self.loader = self.stack.enter_context(
            patch("app.engines.native_halcon.ctypes.CDLL", return_value=self.exports)
        )
        self.phases = []

    def health_reply(self, output, capacity):
        encoded = json.dumps(self.health).encode()
        self.assertLess(len(encoded), capacity)
        output.value = encoded
        return 0

    def create_bridge(self):
        return NativeDsmHalconBridge(str(self.library), progress=self.phases.append)

    def test_ready_runtime_reports_each_phase_once_in_order_without_inspecting(self):
        bridge = self.create_bridge()
        self.assertEqual(
            self.phases,
            [
                "loading-native-library",
                "checking-native-exports",
                "checking-halcon-runtime",
                "native-health-ready",
            ],
        )
        self.loader.assert_called_once_with(str(self.library.resolve()))
        self.exports.bridge_health_json.assert_called_once()
        self.exports.inspect_lens_quad_json.assert_not_called()
        self.exports.bridge_version.assert_not_called()
        self.assertEqual(bridge.version, "fixture-native-version")

    def test_loader_failure_reports_only_loading_phase_and_preserves_error(self):
        self.loader.side_effect = OSError("fixture missing HALCON dependency")
        with self.assertRaisesRegex(OSError, "fixture missing HALCON dependency"):
            self.create_bridge()
        self.assertEqual(self.phases, ["loading-native-library"])
        self.exports.bridge_health_json.assert_not_called()
        self.exports.inspect_lens_quad_json.assert_not_called()

    def test_missing_export_stops_before_runtime_check(self):
        self.loader.return_value = SimpleNamespace()
        with self.assertRaisesRegex(RuntimeError, "obsolete single-image bridge"):
            self.create_bridge()
        self.assertEqual(
            self.phases, ["loading-native-library", "checking-native-exports"]
        )
        self.exports.bridge_health_json.assert_not_called()

    def test_expired_feature_preserves_original_reason_and_never_reports_ready(self):
        reason = "HALCON error #2042: Feature has expired"
        self.health = {"ready": False, "error": reason}
        with self.assertRaisesRegex(RuntimeError, reason) as raised:
            self.create_bridge()
        self.assertEqual(str(raised.exception), reason)
        self.assertEqual(
            self.phases,
            [
                "loading-native-library",
                "checking-native-exports",
                "checking-halcon-runtime",
            ],
        )
        self.exports.inspect_lens_quad_json.assert_not_called()
        self.exports.bridge_version.assert_not_called()

    def test_windows_pins_selected_runtime_before_loading_the_bridge(self):
        self.library = self.library.with_suffix(".dll")
        self.library.touch()
        root = self.library.parent / "selected-runtime"
        configuration = SimpleNamespace(
            halcon_arch="",
            halcon_root_path=root,
            license_path=None,
            algorithm_path=None,
        )
        os.environ.update(
            HALCON_ROOT="old-root", HALCONROOT="other-root", HALCONARCH="old-arch"
        )
        order = Mock()
        order.attach_mock(self.loader, "bridge_load")
        diagnostic = Mock()
        with (
            patch.object(native_halcon, "settings", configuration),
            patch.object(
                native_halcon, "os", SimpleNamespace(name="nt", environ=os.environ)
            ),
            patch.object(native_halcon, "WindowsHalconRuntime") as runtime,
        ):
            order.attach_mock(runtime.return_value.load, "runtime_load")
            bridge = NativeDsmHalconBridge(
                str(self.library), progress=self.phases.append, diagnostic=diagnostic
            )
            runtime.assert_called_once_with(
                root, "x64-win64", progress=self.phases.append, diagnostic=diagnostic
            )
            self.assertIs(bridge._windows_runtime, runtime.return_value)
        self.assertEqual(
            [call[0] for call in order.mock_calls], ["runtime_load", "bridge_load"]
        )
        self.assertEqual(os.environ["HALCONROOT"], str(root))
        self.assertEqual(os.environ["HALCON_ROOT"], str(root))
        self.assertEqual(os.environ["HALCONARCH"], "x64-win64")

    def test_linux_does_not_preload_windows_runtime(self):
        self.library = self.library.with_suffix(".so")
        self.library.touch()
        with (
            patch.object(
                native_halcon, "os", SimpleNamespace(name="posix", environ=os.environ)
            ),
            patch.object(native_halcon, "WindowsHalconRuntime") as runtime,
        ):
            self.create_bridge()
        runtime.assert_not_called()
        self.loader.assert_called_once_with(str(self.library.resolve()))

    def test_health_logs_actual_runtime_version_not_the_bridge_build_label(self):
        self.health["halcon_version"] = "26.05.0.1"
        diagnostic = Mock()
        NativeDsmHalconBridge(str(self.library), diagnostic=diagnostic)
        diagnostic.assert_called_once_with("HALCON runtime ready; version=26.05.0.1")
        self.exports.bridge_version.assert_not_called()
        self.exports.inspect_lens_quad_json.assert_not_called()
