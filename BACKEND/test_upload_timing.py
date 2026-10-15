"""Regression checks for large folder uploads and four-camera timing."""
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.main import app
from app.services.halcon_adapter import inspect_sample
from app.models.schemas import FilenameMetadata, ImageRecord, SampleRecord


class UploadTimingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="lens-upload-test-")
        self.storage = patch.object(settings, "storage_root", self.directory.name)
        self.storage.start()
        self.client = TestClient(app)
        image = BytesIO()
        Image.new("L", (1, 1), 128).save(image, "BMP")
        self.image = image.getvalue()

    def tearDown(self):
        self.client.close()
        self.storage.stop()
        self.directory.cleanup()

    def upload(self, count):
        channels = ("h", "d", "n", "p")
        names = [f"Folder/Lens{i // 4}.{channels[i % 4]}.bmp" for i in range(count)]
        parts = [("files", (name, self.image, "image/bmp")) for name in names]
        parts.extend(("relative_paths", (None, name)) for name in names)
        parts.append(("name", (None, "Large folder regression")))
        return self.client.post("/api/v1/datasets/upload-folder", files=parts)

    def test_more_than_1000_files_and_fields(self):
        response = self.upload(1004)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["image_count"], 1004)
        self.assertEqual(payload["sample_count"], 251)
        self.assertEqual(set(payload["samples"][0]["images"]), {"h", "d", "n", "p"})

    def test_configured_count_limit_is_still_enforced(self):
        with patch.object(settings, "max_upload_files", 8):
            response = self.upload(9)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Too many files", response.json()["detail"])

    def test_size_limit_is_still_enforced(self):
        with patch.object(settings, "max_upload_mb", 0):
            response = self.upload(4)
        self.assertEqual(response.status_code, 413)

    def test_unsafe_relative_path_is_rejected(self):
        response = self.client.post("/api/v1/datasets/upload-folder", files=[
            ("files", ("Lens.h.bmp", self.image, "image/bmp")),
            ("relative_paths", (None, "../Lens.h.bmp")),
        ])
        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsafe path", response.json()["detail"])

    def test_mismatched_relative_paths_are_rejected(self):
        response = self.client.post("/api/v1/datasets/upload-folder", files=[
            ("files", ("Lens.h.bmp", self.image, "image/bmp")),
            ("relative_paths", (None, "Lens.h.bmp")),
            ("relative_paths", (None, "Lens.d.bmp")),
        ])
        self.assertEqual(response.status_code, 400)

    def test_four_channels_share_one_measured_duration(self):
        paths = {}
        for channel in ("h", "d", "n", "p"):
            target = Path(self.directory.name) / f"test.{channel}.bmp"
            Image.new("L", (1, 1), 128).save(target)
            paths[channel] = str(target)
        sample = SampleRecord(id="test", base_name="test", category="test",
            metadata=FilenameMetadata(), images={channel: ImageRecord(channel=channel,
                filename=f"test.{channel}.bmp", absolute_path=paths[channel],
                relative_path=f"test.{channel}.bmp") for channel in ("h", "d", "n", "p")})
        with patch("app.services.halcon_adapter.BRIDGE") as bridge, patch(
            "app.services.halcon_adapter.time.perf_counter", side_effect=[10, 10.123456]
        ):
            bridge.version = "test"
            bridge.inspect_lens.return_value = {"status": "OK", "defects": []}
            results = inspect_sample(sample)
            bridge.inspect_lens.assert_called_once()
        self.assertEqual(len(results), 4)
        self.assertTrue(all(row.elapsed_ms == 123.456 for row in results))


if __name__ == "__main__":
    unittest.main()
