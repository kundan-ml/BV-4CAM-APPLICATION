"""Frame uploads preserve real illumination identity and engine requirements."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image
from starlette.datastructures import UploadFile

from app.api.endpoints import inspection
from app.core.config import settings


class PartialFrameUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_two_three_and_four_images_reach_the_engine_without_substitution(
        self,
    ):
        for channels in [("h",), ("h", "n"), ("h", "n", "p"), ("h", "d", "n", "p")]:
            with (
                self.subTest(channels=channels),
                tempfile.TemporaryDirectory() as temporary,
            ):
                seen = []

                def infer(paths):
                    seen.append(
                        {key: Path(value).read_bytes() for key, value in paths.items()}
                    )
                    return {"status": "OK", "defects": [], "measurements": {}}

                values = {
                    key: UploadFile(io.BytesIO(key.encode()), filename=f"{key}.bmp")
                    for key in channels
                }
                with (
                    patch.object(settings, "storage_root", temporary),
                    patch.object(inspection, "_require"),
                    patch.object(
                        inspection.system_state.SYSTEM_SETTINGS, "output_directory", ""
                    ),
                    patch.object(inspection, "inspect_frame_paths", infer),
                ):
                    result = await inspection.inspect_frame(
                        bright_field=values.get("h"),
                        dark_field=values.get("d"),
                        spot=values.get("n"),
                        phase_contrast=values.get("p"),
                    )
                self.assertEqual(result["status"], "OK")
                self.assertEqual(seen, [{key: key.encode() for key in channels}])

    async def test_uploaded_frame_is_saved_with_the_engine_defect(self):
        frame = io.BytesIO()
        Image.new("L", (100, 100)).save(frame, "BMP")
        frame.seek(0)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "output"
            with (
                patch.object(settings, "storage_root", temporary),
                patch.object(inspection, "_require"),
                patch.object(
                    inspection.system_state.SYSTEM_SETTINGS,
                    "output_directory",
                    str(output),
                ),
                patch.object(
                    inspection,
                    "inspect_frame_paths",
                    return_value={
                        "status": "NOK",
                        "defects": [
                            {"name": "Scratch", "bbox_xywh_norm": [0.2, 0.4, 0.3, 0.2]},
                        ],
                    },
                ),
            ):
                response = await inspection.inspect_frame(
                    dark_field=UploadFile(frame, filename="capture.bmp")
                )
            self.assertEqual(response["status"], "NOK")
            (saved,) = (output / "Inspection Images").glob("*/Scratch/frame.d.bmp")
            with Image.open(saved) as image:
                self.assertEqual(image.getpixel((50, 50)), (255, 82, 82))
            self.assertFalse(list(Path(temporary).glob("lens-frame-*")))
            self.assertFalse(list(saved.parent.parent.glob(".frame-*")))

    async def test_empty_request_fails_before_engine(self):
        with (
            patch.object(inspection, "_require"),
            patch.object(inspection, "inspect_frame_paths") as infer,
        ):
            with self.assertRaises(HTTPException) as raised:
                await inspection.inspect_frame()
            self.assertEqual(raised.exception.status_code, 422)
            infer.assert_not_called()

    async def test_missing_required_model_channel_remains_an_error_not_ok(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(settings, "storage_root", temporary),
            patch.object(inspection, "_require"),
            patch.object(
                inspection.system_state.SYSTEM_SETTINGS, "output_directory", ""
            ),
            patch.object(
                inspection,
                "inspect_frame_paths",
                side_effect=ValueError("ML illumination missing: h"),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await inspection.inspect_frame(
                    spot=UploadFile(io.BytesIO(b"n"), filename="n.bmp")
                )
            self.assertEqual(raised.exception.status_code, 422)
            self.assertIn("missing: h", raised.exception.detail)
