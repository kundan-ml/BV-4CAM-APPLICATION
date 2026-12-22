import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from app.api.endpoints.focus import _import_lens_snapshot
from app.api.endpoints.history import _write_lens_snapshot
from app.core.config import settings
from app.models.history import LensSnapshotRequest
from app.models.system import SystemSettings
from app.services import storage_service, system_state
from app.services.focus_checks import evaluate
from app.services.output_storage import inspection_image_set, save_image_set, validate_output_directory


class StorageAndFocusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Windows TEMP may use RUNNER~1, while output validation resolves it to
        # runneradmin. Compare canonical paths, not different names for one folder.
        self.base = Path(temporary.name).resolve()
        self.station = self.base / "station"
        self.output = self.base / "selected storage"
        self.enterContext(patch.object(settings, "storage_root", str(self.station)))
        self.enterContext(
            patch.object(
                system_state,
                "SYSTEM_SETTINGS",
                SystemSettings(output_directory=validate_output_directory(str(self.output))),
            )
        )
        self.enterContext(patch.object(system_state, "add_log"))

    def snapshot_file(self, path="n/lens.n.png"):
        image = io.BytesIO()
        Image.new("L", (32, 24), 150).save(image, "PNG")
        original = image.getvalue()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(path, original)
        archive.seek(0)
        return archive, original

    def test_one_image_snapshot_can_be_saved_reopened_and_evaluated(self):
        archive, original = self.snapshot_file()
        dataset = _import_lens_snapshot(archive, 2)
        self.assertEqual(dataset.source_type, "setup-upload")
        sample = dataset.samples[0]
        self.assertEqual(set(sample.images), {"n"})
        result = evaluate(
            sample.images["n"].absolute_path, "n", "lens", system_state.FOCUS_CONFIG
        )
        self.assertEqual(result["raw"]["brightness"], 150)
        self.assertIsNone(result["raw"]["outer_circle_diameter"])
        save_image_set(*inspection_image_set(dataset.id, sample))
        copies = list((self.output / "Inspection Images").rglob("*.png"))
        self.assertEqual([item.read_bytes() for item in copies], [original])
        saved = _write_lens_snapshot(
            LensSnapshotRequest(dataset_id=dataset.id, sample_id=sample.id)
        )
        self.assertTrue(saved.is_relative_to(self.output / "Snapshots"))
        with zipfile.ZipFile(saved) as bundle:
            self.assertEqual(bundle.read(bundle.namelist()[0]), original)
        self.assertEqual(storage_service._target_root(), self.output / "Image Storage")
        self.assertTrue((self.station / "catalogs").is_dir())

    def test_snapshot_with_path_traversal_is_rejected(self):
        archive, _ = self.snapshot_file("../n/lens.n.png")
        with self.assertRaises(HTTPException) as failure:
            _import_lens_snapshot(archive, 1)
        self.assertEqual(failure.exception.status_code, 422)
        self.assertFalse((self.station / "catalogs").exists())

    def test_relative_storage_location_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "absolute storage location"):
            validate_output_directory("relative/path")

    def test_output_directory_alias_resolves_to_the_same_storage(self):
        alias = self.base / "storage alias"
        try:
            alias.symlink_to(self.output, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Directory symlinks are unavailable: {error}")
        self.assertEqual(
            validate_output_directory(str(alias)), str(self.output.resolve())
        )
