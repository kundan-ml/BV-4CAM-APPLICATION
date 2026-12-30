"""Offline provisioning tests without drivers, model execution or external downloads."""

import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[2] / "scripts/deployment/install_runtime.py"
spec = importlib.util.spec_from_file_location("install_runtime", SCRIPT)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class OfflineDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.bundle = self.root / "Runtime"
        self.data = self.root / "selected data"
        weights = self.data / runtime.MODEL_PATHS["detection"]
        weights.parent.mkdir(parents=True)
        weights.write_bytes(b"existing checkpoint fixture")

    def test_update_missing_environment_preserves_custom_model_settings(self):
        settings = self.data / "config" / "ml-inspection.ini"
        settings.parent.mkdir()
        settings.write_text(
            "[model]\nmodel_path = models/custom.pt\n"
            "python_executable = old-python\nconfidence = 0.317\n"
            "[classes]\nAB = 0.531, NOK\n",
            encoding="utf-8",
        )
        managed = self.data / "ml-runtime" / "detection-cpu" / "python.exe"
        with (
            patch.object(runtime, "has_nvidia_driver", return_value=True),
            patch.object(runtime, "probe", return_value=False),
            patch.object(
                runtime,
                "prepare_environment",
                side_effect=[RuntimeError("GPU unavailable"), managed],
            ) as setup,
        ):
            runtime.configure_model(self.bundle, self.data, "detection", "auto")
        self.assertEqual(
            [call.args[-1] for call in setup.call_args_list], ["cu128", "cpu"]
        )
        updated = settings.read_text()
        self.assertIn("model_path = models/custom.pt", updated)
        self.assertIn("confidence = 0.317", updated)
        self.assertIn("AB = 0.531, NOK", updated)
        self.assertIn(f"python_executable = {managed}", updated)
        self.assertFalse(settings.with_suffix(".json").exists())

    def test_working_external_environment_and_settings_are_reused(self):
        settings = self.data / "config" / "ml-inspection.json"
        settings.parent.mkdir()
        original = json.dumps({"python_executable": "installed-python", "device": "0"})
        settings.write_text(original, encoding="utf-8")
        with (
            patch.object(runtime, "probe", return_value=True) as verify,
            patch.object(runtime, "prepare_environment") as setup,
        ):
            runtime.configure_model(self.bundle, self.data, "detection", "auto")
        setup.assert_not_called()
        verify.assert_called_once_with(self.data / "installed-python", "cu128")
        self.assertEqual(settings.read_text(), original)

    def test_legacy_seed_selects_matching_epoch54_recipe(self):
        defaults = self.bundle / "config"
        defaults.mkdir(parents=True)
        legacy = '{"model_path": "models/ml/epoch26.pt", "python_executable": ""}'
        (defaults / "ml-inspection.ini").write_text(
            "[model]\nmodel_path = models/ml/epoch54.pt\n[classes]\nAB = 0.2, OK\n",
            encoding="utf-8",
        )
        (defaults / "ml-inspection.json").write_text(legacy, encoding="utf-8")
        destination = self.data / "config"
        destination.mkdir()
        (destination / "ml-inspection.json").write_text(legacy, encoding="utf-8")
        managed = self.data / "python"
        with patch.object(runtime, "prepare_environment", return_value=managed):
            runtime.configure_model(self.bundle, self.data, "detection", "cpu")
        saved = (destination / "ml-inspection.ini").read_text()
        self.assertIn("model_path = models/ml/epoch54.pt", saved)
        self.assertIn("AB = 0.2, OK", saved)
        self.assertEqual((destination / "ml-inspection.json").read_text(), legacy)

    def test_halcon_archive_licence_cannot_enter_distribution(self):
        archive = self.root / "runtime.tar.gz"
        with tarfile.open(archive, "w:gz") as stream:
            member = tarfile.TarInfo("license/license.dat")
            member.size = 7
            stream.addfile(member, io.BytesIO(b"fixture"))
        with self.assertRaisesRegex(ValueError, "licence"):
            runtime.extract_halcon(archive, self.data / "halcon/runtime")
        self.assertFalse((self.data / "halcon/runtime/license/license.dat").exists())
