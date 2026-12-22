"""Portable resource regressions using temporary files and no native inference."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import PropertyMock, patch

from app.core.config import settings


BACKEND_SOURCE = Path(__file__).resolve().parents[1]


def load_service(name: str):
    """Give each simulated executable fresh constants without changing imports."""
    spec = importlib.util.spec_from_file_location(
        f"portable_test_{name}", BACKEND_SOURCE / "app" / "services" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PortableServicePathTests(unittest.TestCase):
    def setUp(self):
        self.python = sys.executable
        self.temporary = tempfile.TemporaryDirectory(prefix="portable-service-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.data = self.root / "data"
        self.bundle = self.root / "bundle"
        self.resources = self.bundle / "resources" / "backend" / "config"
        self.resources.mkdir(parents=True)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ, {"LENS_DATA_DIR": str(self.data)}))
        self.stack.enter_context(patch.object(sys, "frozen", True, create=True))
        self.stack.enter_context(patch.object(sys, "_MEIPASS", str(self.bundle), create=True))
        self.stack.enter_context(patch.object(sys, "executable", str(self.root / "LensInspection.exe")))

    def test_tray_capacity_is_saved_outside_bundle_and_survives_next_start(self):
        bundled = self.resources / "tray-layout.json"
        original = json.dumps({"images_per_tray": 16, "supported_images_per_tray": [12, 14, 16]})
        bundled.write_text(original, encoding="utf-8")
        service = load_service("tray_layout")
        self.assertEqual(service.TRAY_LAYOUT_PATH, self.data / "config" / "tray-layout.json")
        self.assertEqual(service.set_images_per_tray(14)["images_per_tray"], 14)
        self.assertEqual(load_service("tray_layout").get_tray_layout()["images_per_tray"], 14)
        self.assertEqual(bundled.read_text(encoding="utf-8"), original)

    def test_operator_legend_edits_survive_start_without_replacing_bundled_defaults(self):
        bundled = self.resources / "status-symbol-legend.json"
        original = json.dumps({
            "statuses": [{"key": "NOK", "color": "#ff0000", "symbol": "!"}],
            "defects": [{"key": "bubble", "label": "Bubble", "color": "#112233", "symbol": "B",
                         "match_terms": ["bubble"], "outcome": "NOK"}],
            "fallback_defect": {"key": "other", "color": "#ff0000", "symbol": "!"},
        })
        bundled.write_text(original, encoding="utf-8")
        service = load_service("status_legend")
        service.update_status_legend({"defects": [{"key": "bubble", "color": "#abcdef", "symbol": "BB"}]})
        defect = load_service("status_legend").get_status_legend()["defects"][0]
        self.assertEqual((defect["color"], defect["symbol"]), ("#abcdef", "BB"))
        self.assertEqual(defect["match_terms"], ["bubble"])
        self.assertEqual(service.STATUS_LEGEND_PATH.parent, self.data / "config")
        self.assertEqual(bundled.read_text(encoding="utf-8"), original)

    def test_script_discovery_uses_resolved_algorithm_path(self):
        algorithms = self.data / "algorithms"
        algorithms.mkdir(parents=True)
        (algorithms / "DSM_BV.hdev").write_text("test fixture", encoding="utf-8")
        service = load_service("bv_scripts")
        with patch.object(settings, "dsm_algo_dir", "algorithms"), patch.object(settings, "halcon_bridge_lib", ""):
            scripts = service.available_scripts("dsm-halcon-unavailable")
            self.assertEqual(settings.algorithm_path, algorithms)
        self.assertEqual([script["name"] for script in scripts], ["DSM_BV.hdev"])
        self.assertFalse(scripts[0]["loaded"])

    def test_folder_browser_defaults_to_configured_images_then_executable_folder(self):
        images = self.data / "images"
        images.mkdir(parents=True)
        (images / "Camera").mkdir()
        service = load_service("local_folders")
        with patch.object(settings, "allow_arbitrary_local_paths", True), \
                patch.object(settings, "app_host", "127.0.0.1"):
            listing = service.list_local_folders()
        self.assertEqual(listing["path"], str(images))
        self.assertEqual([folder["name"] for folder in listing["folders"]], ["Camera"])
        with patch.object(type(settings), "default_dataset_path", new_callable=PropertyMock, return_value=self.data / "missing"), \
                patch.object(settings, "allow_arbitrary_local_paths", True), \
                patch.object(settings, "app_host", "127.0.0.1"):
            self.assertEqual(service.list_local_folders()["path"], str(self.root))

    def test_manual_route_serves_resolved_path_without_loading_native_library(self):
        # A subprocess isolates import-time state/database paths from all other
        # tests. Only this temporary data folder can receive startup defaults.
        document = self.data / "manual.pdf"
        document.parent.mkdir(parents=True)
        document.write_bytes(b"%PDF-1.4\nportable test fixture\n")
        script = """
import sys
from pathlib import Path
from unittest.mock import PropertyMock, patch
from app.core.config import settings
settings.storage_root = sys.argv[2]
settings.halcon_bridge_lib = ""
with patch("ctypes.CDLL", side_effect=AssertionError("Native library loading is forbidden")):
    from app.api import routes
with patch.object(type(settings), "manual_path", new_callable=PropertyMock, return_value=Path(sys.argv[1])):
    response = routes.manual()
    assert Path(response.path) == Path(sys.argv[1])
    assert response.media_type == "application/pdf"
with patch.object(type(settings), "manual_path", new_callable=PropertyMock, return_value=Path(sys.argv[1] + ".missing")):
    try:
        routes.manual()
    except routes.HTTPException as error:
        assert error.status_code == 404
    else:
        raise AssertionError("Missing manual must return 404")
"""
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(BACKEND_SOURCE) + os.pathsep + environment.get("PYTHONPATH", "")
        result = subprocess.run(
            [self.python, "-c", script, str(document), str(self.data / "storage")],
            cwd=self.root, env=environment, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
