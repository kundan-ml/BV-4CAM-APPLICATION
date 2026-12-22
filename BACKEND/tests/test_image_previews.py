from __future__ import annotations

import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.core.config import settings
from app.models.schemas import DatasetManifest, FilenameMetadata, ImageRecord, SampleRecord
from app.services import catalog, image_previews


class ImagePreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="preview-tests-")
        self.root = Path(self.temporary.name)
        self.storage_override = patch.object(settings, "storage_root", str(self.root / "storage"))
        self.storage_override.start()
        self.source = self.root / "frame.tif"
        Image.new("RGB", (800, 600), (25, 65, 135)).save(self.source, "TIFF")
        self.manifest = DatasetManifest(
            id="test-dataset", name="Test", source_type="local-path", source_path=str(self.root),
            created_at=datetime.now(timezone.utc), sample_count=1, image_count=1,
            categories={"good": 1}, channels={"h": 1}, samples=[SampleRecord(
                id="sample-1", category="good", base_name="frame", metadata=FilenameMetadata(),
                images={"h": ImageRecord(channel="h", filename=self.source.name,
                                          absolute_path=str(self.source), relative_path=self.source.name)},
            )],
        )
        catalog.save_manifest(self.manifest)

    def tearDown(self) -> None:
        self.storage_override.stop()
        self.temporary.cleanup()

    def preview(self, **options: object) -> Path:
        return image_previews.get_image_preview("test-dataset", "sample-1", "h", **options)

    def test_default_is_full_resolution_lossless_png(self) -> None:
        target = self.preview()
        with Image.open(target) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (800, 600))
            self.assertEqual(image.getpixel((200, 200)), (25, 65, 135))

    def test_thumbnail_is_small_webp_with_preserved_aspect_ratio(self) -> None:
        target = self.preview(width=384, image_format="webp")
        with Image.open(target) as image:
            self.assertEqual(image.format, "WEBP")
            self.assertEqual(image.size, (384, 288))
        self.assertLess(target.stat().st_size, self.preview().stat().st_size)

    def test_portrait_and_small_images_are_not_cropped_or_enlarged(self) -> None:
        Image.new("RGB", (600, 800), (120, 80, 20)).save(self.source, "TIFF")
        with Image.open(self.preview(width=384, image_format="webp")) as image:
            self.assertEqual(image.size, (288, 384))
        Image.new("RGB", (80, 60), (120, 80, 20)).save(self.source, "TIFF")
        with Image.open(self.preview(width=384, image_format="webp")) as image:
            self.assertEqual(image.size, (80, 60))

    def test_thumbnail_supports_16_bit_tiff_without_changing_full_preview(self) -> None:
        Image.new("I;16", (800, 600), 32768).save(self.source, "TIFF")
        with Image.open(self.preview()) as image:
            self.assertEqual(image.getpixel((20, 20)), 32768)
        with Image.open(self.preview(width=384, image_format="webp")) as image:
            self.assertEqual(image.size, (384, 288))
            self.assertTrue(all(120 <= channel <= 135 for channel in image.convert("RGB").getpixel((20, 20))))

    def test_disk_cache_does_not_reopen_source_or_parse_manifest(self) -> None:
        with patch.object(DatasetManifest, "model_validate_json", wraps=DatasetManifest.model_validate_json) as load:
            first = self.preview(width=384, image_format="webp")
            with patch.object(image_previews.Image, "open", side_effect=AssertionError("Cache hit decoded source")):
                second = self.preview(width=384, image_format="webp")
                full = self.preview(width=384, image_format="webp")
            self.assertEqual(first, second)
            self.assertEqual(first, full)
            self.assertEqual(load.call_count, 1)

    def test_source_signature_invalidates_cached_thumbnail(self) -> None:
        first = self.preview(width=384, image_format="webp")
        old_stat = self.source.stat()
        Image.new("RGB", (800, 600), (230, 20, 25)).save(self.source, "TIFF")
        os.utime(self.source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000_000))
        second = self.preview(width=384, image_format="webp")
        self.assertNotEqual(first, second)
        with Image.open(second) as image:
            self.assertGreater(image.convert("RGB").getpixel((10, 10))[0], 220)

    def test_source_size_change_invalidates_even_with_restored_mtime(self) -> None:
        first = self.preview(width=384, image_format="webp")
        old_stat = self.source.stat()
        Image.new("RGB", (400, 600), (230, 20, 25)).save(self.source, "TIFF")
        os.utime(self.source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        second = self.preview(width=384, image_format="webp")
        self.assertNotEqual(first, second)
        with Image.open(second) as image:
            self.assertEqual(image.size, (256, 384))

    def test_lookup_cache_does_not_share_mutable_manifest_models(self) -> None:
        first = self.preview(width=384, image_format="webp")
        loaded = catalog.load_manifest("test-dataset")
        loaded.samples[0].images["h"].absolute_path = str(self.root / "not-saved.tif")
        self.assertEqual(first, self.preview(width=384, image_format="webp"))

    def test_manifest_update_invalidates_image_lookup(self) -> None:
        first = self.preview(width=384, image_format="webp")
        replacement = self.root / "replacement.bmp"
        Image.new("RGB", (400, 800), (30, 180, 40)).save(replacement, "BMP")
        self.manifest.samples[0].images["h"].absolute_path = str(replacement)
        catalog.save_manifest(self.manifest)
        second = self.preview(width=384, image_format="webp")
        self.assertNotEqual(first, second)
        with Image.open(second) as image:
            self.assertEqual(image.size, (192, 384))

    def test_concurrent_generation_is_atomic_and_only_decodes_once(self) -> None:
        with patch.object(image_previews.Image, "open", wraps=Image.open) as image_open:
            with ThreadPoolExecutor(max_workers=8) as pool:
                targets = list(pool.map(lambda _: self.preview(width=384, image_format="webp"), range(16)))
            self.assertEqual(len(set(targets)), 1)
            self.assertEqual(image_open.call_count, 1)
        self.assertFalse(list(targets[0].parent.glob(".preview-*")))
        with Image.open(targets[0]) as image:
            image.load()
            self.assertEqual(image.size, (384, 288))

    def test_errors_do_not_leave_partial_variants(self) -> None:
        with self.assertRaises(FileNotFoundError):
            image_previews.get_image_preview("missing", "sample-1", "h")
        with self.assertRaisesRegex(FileNotFoundError, "Unknown sample"):
            image_previews.get_image_preview("test-dataset", "missing", "h")
        with self.assertRaisesRegex(FileNotFoundError, "Channel not found"):
            image_previews.get_image_preview("test-dataset", "sample-1", "d")
        with self.assertRaises(ValueError):
            self.preview(width=1025)
        with self.assertRaises(ValueError):
            self.preview(image_format="jpeg")
        self.source.unlink()
        with self.assertRaises(FileNotFoundError):
            self.preview()

    def test_route_contract_and_invalid_query_values(self) -> None:
        # Import with temporary storage already configured: system-state module
        # initialization must never write to the developer's real history.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.routes import router

        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            path = "/api/v1/datasets/test-dataset/preview/sample-1/h.png"
            full = client.get(path)
            self.assertEqual(full.status_code, 200)
            self.assertEqual(full.headers["content-type"], "image/png")
            with Image.open(io.BytesIO(full.content)) as image:
                self.assertEqual(image.size, (800, 600))
            thumbnail = client.get(f"{path}?width=384&format=webp")
            self.assertEqual(thumbnail.status_code, 200)
            self.assertEqual(thumbnail.headers["content-type"], "image/webp")
            self.assertIn("must-revalidate", thumbnail.headers["cache-control"])
            with Image.open(io.BytesIO(thumbnail.content)) as image:
                self.assertEqual(image.size, (384, 288))
            for query in ("width=-1", "width=1025", "format=jpeg"):
                self.assertEqual(client.get(f"{path}?{query}").status_code, 422)
            self.assertEqual(client.get(path.replace("h.png", "d.png")).status_code, 404)
            self.source.write_bytes(b"not an image")
            self.assertEqual(client.get(path).status_code, 415)
            self.assertFalse(list((settings.storage_path / "previews").rglob(".preview-*")))


if __name__ == "__main__":
    unittest.main()
