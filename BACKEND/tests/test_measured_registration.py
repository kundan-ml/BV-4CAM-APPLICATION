"""Registration regression coverage with a known shifted grid and fake cameras."""

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.api.endpoints import registration
from app.core.config import settings
from app.hardware.contracts import CapturedImage
from app.models.auth import UserSession
from app.models.hardware import HeadCapture, ImageFrame
from app.services import system_state
from app.services.catalog import list_manifests


def grid(x_shift: int = 0, y_shift: int = 0) -> Image.Image:
    image = Image.new("L", (800, 760), 215)
    draw = ImageDraw.Draw(image)
    for row in range(-3, 4):
        for column in range(-3, 4):
            x, y = 400 + column * 96 + x_shift, 380 + row * 96 + y_shift
            radius = 33 if row == column == 0 else 16
            draw.rectangle((x - radius, y - radius, x + radius, y + radius), fill=22)
    return image


class MeasuredRegistrationTests(TestCase):
    def test_read_grid_fit_review_and_independent_live_capture(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(settings, "storage_root", directory),
            patch.object(settings, "app_host", "127.0.0.1"),
            patch.object(settings, "dataset_import_roots", []),
            patch.object(settings, "allow_arbitrary_local_paths", True),
            patch.object(system_state, "MODE", "SETUP"),
        ):
            folder = Path(directory) / "inputs"
            folder.mkdir()
            app = FastAPI()
            app.include_router(registration.router)
            shifts = {"h": (0, 0), "d": (7, -5), "n": (-8, 4), "p": (13, 7)}
            timestamp = datetime.now(timezone.utc).isoformat()
            frames, images = [], []
            for number, (channel, (x, y)) in enumerate(shifts.items(), 1):
                grid(x, y).save(folder / f"1#{number}.tif")
                # A fresh dark-field capture is deliberately shifted one
                # additional pixel. Verification must expose it, not refit it.
                stream = BytesIO()
                grid(x + int(channel == "d"), y).save(stream, "PNG")
                frames.append(
                    ImageFrame(
                        camera_id=channel,
                        serial=channel,
                        channel=channel,
                        width=800,
                        height=760,
                        pixel_format="Mono8",
                        captured_at=timestamp,
                        sequence=number,
                    )
                )
                images.append(
                    CapturedImage(stream.getvalue(), 800, 760, "Mono8", timestamp)
                )
            capture = HeadCapture(
                head=1, capture_id="fixture", capture_span_ms=1, frames=frames
            )
            with (
                TestClient(app, client=("127.0.0.1", 5000)) as client,
                patch.object(
                    system_state,
                    "SESSION",
                    UserSession(username="operator", role="Operator", logged_in=True),
                ),
                patch.object(
                    registration,
                    "call_camera",
                    AsyncMock(return_value=(capture, images)),
                ),
            ):
                listing = client.post(
                    "/registration/source-folder", json={"path": str(folder)}
                )
                self.assertEqual(listing.status_code, 200, listing.text)
                source = listing.json()
                response = client.post(
                    "/registration/calibrate",
                    json={
                        "dataset_id": source["dataset_id"],
                        "sample_id": source["sets"][0]["id"],
                        "method": "global",
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                dark = next(
                    item for item in result["channels"] if item["channel"] == "d"
                )
                self.assertAlmostEqual(dark["dx_px"], -7, delta=0.08)
                self.assertAlmostEqual(dark["dy_px"], 5, delta=0.08)
                self.assertLess(dark["held_out_rmse_px"], 0.1)
                self.assertEqual(dark["matched_boxes"], 49)
                overlay = client.get(
                    "/registration/aligned/1/d.png",
                    params={"run_id": result["run_id"], "overlay": True},
                )
                self.assertEqual(overlay.status_code, 200, overlay.text[:100])
                with Image.open(BytesIO(overlay.content)) as image:
                    self.assertEqual(image.size, (800, 760))
                    self.assertEqual(image.getpixel((400, 380)), (22, 22, 22))

                review = client.post(
                    "/registration/verify-live/1", params={"run_id": result["run_id"]}
                )
                self.assertEqual(review.status_code, 200, review.text)
                fresh_dark = next(
                    item
                    for item in review.json()["measurements"]
                    if item["channel"] == "d"
                )
                self.assertAlmostEqual(fresh_dark["rmse_px"], 1, delta=0.1)
                self.assertEqual(
                    client.get("/registration/current?camera_head=1").json()["run_id"],
                    result["run_id"],
                )
                self.assertTrue(
                    all(
                        manifest.source_type == "setup-upload"
                        for manifest in list_manifests()
                    )
                )

                # A bad target reports an error and keeps the last good registration.
                Image.new("L", (800, 760), 210).save(folder / "1#4.tif")
                invalid = client.post(
                    "/registration/calibrate",
                    json={
                        "dataset_id": source["dataset_id"],
                        "sample_id": source["sets"][0]["id"],
                        "method": "global",
                    },
                )
                self.assertEqual(invalid.status_code, 422, invalid.text)
                self.assertEqual(
                    client.get("/registration/current?camera_head=1").json()["run_id"],
                    result["run_id"],
                )
