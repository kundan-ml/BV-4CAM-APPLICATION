from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.core.build_identity import BACKEND_API_VERSION, NOT_REPORTED, build_identity
from app.services import inspection_provenance as provenance


class InspectionProvenanceTests(TestCase):
    def test_missing_build_metadata_is_not_invented_and_paths_are_rejected(self):
        with TemporaryDirectory() as root, patch("sys._MEIPASS", root, create=True):
            build_identity.cache_clear()
            self.addCleanup(build_identity.cache_clear)
            self.assertEqual(build_identity(), {"backend_api_version": BACKEND_API_VERSION})
            (Path(root) / "build-identity.json").write_text('{"application_version":"6.0.0","source_revision":"C:/private"}')
            build_identity.cache_clear()
            result = build_identity()
            self.assertEqual(result["application_version"], "6.0.0")
            self.assertNotIn("source_revision", result)

    def test_configuration_and_completed_inference_are_separate_from_loaded_runtime(self):
        with (
            patch.object(provenance, "_seen", {}),
            patch.object(provenance, "algorithm_identity", return_value=NOT_REPORTED),
            patch.object(provenance, "_configuration_snapshot", return_value={"configured_model": "model.pt", "configuration_sha256": "test-id"}),
            patch.object(provenance.engines, "existing", return_value=SimpleNamespace(runtime_loaded=False)),
        ):
            stage = next(item for item in provenance.version_details()["stages"] if item["stage"] == "detection")
            self.assertEqual(stage["configured"], "model.pt")
            self.assertIs(stage["loaded"], False)
            self.assertIsNone(stage["last_completed_inspection"])
            raw = {"measurements": {"detection_execution": "executed"}}
            self.assertEqual(provenance.result_measurements("pipeline", raw)["detection_configuration_sha256"], "test-id")
            stage = next(item for item in provenance.version_details()["stages"] if item["stage"] == "detection")
            self.assertIsNotNone(stage["last_completed_inspection"])
            self.assertIs(stage["loaded"], False)
