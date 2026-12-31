import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from app.api.endpoints.focus import _import_lens_snapshot
from app.api.endpoints.history import _write_lens_snapshot
from app.core.config import settings
from app.models.history import LensSnapshotRequest
from app.models.inspection import DefectPrediction, SampleInspection
from app.models.system import SystemSettings
from app.recording.export import InspectionImages, export_inspection_images
from app.services import storage_service, system_state
from app.services.focus_checks import evaluate
from app.services.output_storage import validate_output_directory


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
                SystemSettings(
                    output_directory=validate_output_directory(str(self.output))
                ),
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
        inspection = SampleInspection(
            dataset_id=dataset.id,
            sample_id=sample.id,
            position=sample.position,
            wt_index=sample.wt_index,
            category=sample.category,
            status="OK",
            channels=[],
            defects=[
                DefectPrediction(name="Accepted", confidence=1, class_outcome="OK")
            ],
            created_at=datetime.now(timezone.utc),
        )
        self.addCleanup(storage_service.shutdown_recording)
        storage_service.enqueue_inspection_images(sample, inspection)
        storage_service.shutdown_recording()
        copies = list((self.output / "Inspection Images").rglob("*.png"))
        self.assertEqual([item.read_bytes() for item in copies], [original])
        self.assertEqual(copies[0].parent.name, "good")
        self.assertEqual(copies[0].name, Path(sample.images["n"].absolute_path).name)
        saved = _write_lens_snapshot(
            LensSnapshotRequest(dataset_id=dataset.id, sample_id=sample.id)
        )
        self.assertTrue(saved.is_relative_to(self.output / "Snapshots"))
        with zipfile.ZipFile(saved) as bundle:
            self.assertEqual(bundle.read(bundle.namelist()[0]), original)
        self.assertEqual(storage_service._target_root(), self.output / "Image Storage")
        self.assertTrue((self.station / "catalogs").is_dir())

    def test_classwise_export_burns_one_detection_into_both_saved_views(self):
        paths = {}
        for channel, size in {"h": (100, 100), "p": (200, 100), "d": (100, 100)}.items():
            path = self.base / f"lens.{channel}.bmp"
            Image.new("L", size, 0).save(path)
            paths[channel] = path
        for source in ("h", "p"):
            with self.subTest(source=source):
                target = self.output / source
                export_inspection_images(
                    InspectionImages(
                        target=target,
                        export_id="lens",
                        sources=paths,
                        status="NOK",
                        defects=[
                            DefectPrediction(
                                name="ML:Scratch",
                                confidence=0.9,
                                source_engine="ml",
                                channel=source,
                                bbox_xywh_norm=[0.2, 0.4, 0.3, 0.2],
                            )
                        ],
                    ),
                    target / ".staged",
                )
                for channel, expected in (("h", (50, 50)), ("p", (100, 50))):
                    with Image.open(target / "Scratch" / paths[channel].name) as image:
                        self.assertEqual(image.getpixel(expected), (255, 82, 82))
                    with Image.open(paths[channel]) as original:
                        self.assertEqual(original.getpixel(expected), 0)
                self.assertEqual(
                    (target / "Scratch" / paths["d"].name).read_bytes(),
                    paths["d"].read_bytes(),
                )

    def test_classwise_images_draw_only_localized_failing_predictions(self):
        paths = {}
        for channel in "hdnp":
            path = self.base / f"lens.{channel}.bmp"
            Image.new("L", (100, 100), 0).save(path)
            paths[channel] = path
        run = self.output / "Inspection Images" / "test-run"
        export = InspectionImages(
            target=run,
            export_id="lens",
            sources=paths,
            status="NOK",
            defects=[
                DefectPrediction(
                    name="ML:Scratch",
                    confidence=0.9,
                    source_engine="ml",
                    channel="d",
                    bbox_xywh_norm=[0.20, 0.40, 0.30, 0.20],
                ),
                DefectPrediction(
                    name="ML:Chip",
                    confidence=0.8,
                    source_engine="ml",
                    channel="p",
                    polygon_norm=[[0.25, 0.45], [0.65, 0.50], [0.45, 0.75]],
                ),
                DefectPrediction(
                    name="Classifier",
                    confidence=0.8,
                    source_engine="ml",
                    channel="h",
                ),
                DefectPrediction(
                    name="ML:Accepted",
                    confidence=0.8,
                    source_engine="ml",
                    channel="n",
                    class_outcome="OK",
                    bbox_xywh_norm=[0.20, 0.40, 0.30, 0.20],
                ),
            ],
        )
        staging = run / ".staged"
        for _ in range(2):
            export_inspection_images(export, staging)
        for folder in ("Chip", "Classifier", "Scratch"):
            with Image.open(run / folder / "lens.d.bmp") as image:
                self.assertEqual(image.format, "BMP")
                self.assertEqual(image.getpixel((50, 50)), (255, 82, 82))
            with Image.open(run / folder / "lens.p.bmp") as image:
                self.assertEqual(image.getpixel((65, 60)), (255, 82, 82))
            for channel in ("h", "n"):
                self.assertEqual(
                    (run / folder / paths[channel].name).read_bytes(),
                    paths[channel].read_bytes(),
                )
        with Image.open(paths["d"]) as original:
            self.assertEqual(original.getpixel((50, 50)), 0)

        combined = run / "_combinations" / "Chip_Classifier_Scratch"
        primary = run / "Chip" / paths["d"].name
        if os.name == "nt":
            shortcut = combined / (primary.name + ".lnk")
            target = subprocess.check_output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "(New-Object -ComObject WScript.Shell).CreateShortcut("
                    "[Console]::ReadLine()).TargetPath",
                ],
                input=str(shortcut) + "\n",
                text=True,
            )
            self.assertEqual(Path(target.strip()).resolve(), primary.resolve())
        else:
            self.assertEqual((combined / primary.name).resolve(), primary)
        suffix = ".lnk" if os.name == "nt" else ""
        self.assertEqual(
            {entry.name for entry in combined.iterdir()},
            {path.name + suffix for path in paths.values()},
        )
        self.assertFalse((run / "Accepted").exists())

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
