import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.catalog import scan_dataset
from app.utils.filename_parser import parse_inspection_filename


class InspectionFilenameTests(unittest.TestCase):
    def test_channel_letters_and_numbered_markers(self):
        for filename, base, channel in (
            ("lens.b.BMP", "lens", "h"),
            ("lens.D.TIFF", "lens", "d"),
            ("lens#3.bmp", "lens", "n"),
            ("lens#4_after.tif", "lens_after", "p"),
            ("lens.b_after.tif", "lens_after", "h"),
            ("lens#2_batch.p.tif", "lens#2_batch", "p"),
            ("lens_FJ-D2#1.tif", "lens", "h"),
            ("B012_CV.4110_#14.tif", "B012_CV.4110_#14", "default"),
        ):
            with self.subTest(filename=filename):
                self.assertEqual(parse_inspection_filename(filename)[:2], (base, channel))

    def test_structured_metadata_survives_alias_removal(self):
        base, channel, meta = parse_inspection_filename("IMG_Im001_M01_C4_FBubble_U01_E02_IO01_U03.b.tiff")
        self.assertTrue(base.endswith("_U03"))
        self.assertEqual(channel, "h")
        self.assertEqual(meta.defect_label, "Bubble")
        self.assertEqual(meta.image_no, "Im001")

    def test_mixed_extensions_and_markers_group_as_one_lens(self):
        with tempfile.TemporaryDirectory() as directory, patch("app.services.catalog.save_manifest"):
            folder = Path(directory)
            for filename in ("lens_Position1.b.bmp", "lens.d_Position1.tiff", "lens#3_Position1.tif", "lens_Position1#4.bmp"):
                (folder / filename).touch()
            manifest = scan_dataset(folder, source_type="local-path")
        self.assertEqual(manifest.sample_count, 1)
        self.assertEqual(set(manifest.samples[0].images), {"h", "d", "n", "p"})
