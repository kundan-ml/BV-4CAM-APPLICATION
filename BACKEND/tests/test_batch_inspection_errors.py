"""Failed lens isolation; all images, history and state use disposable storage."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import importlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from app.core.config import settings
from app.models.schemas import DatasetManifest, FilenameMetadata, ImageRecord, SampleRecord


CHANNELS = ("h", "d", "n", "p")


class BatchInspectionErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="batch-error-tests-")
        self.root = Path(self.temporary.name)
        self.patches = ExitStack()
        self.patches.enter_context(patch.object(settings, "storage_root", str(self.root)))
        self.patches.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        self.adapter = importlib.import_module("app.services.halcon_adapter")
        self.jobs = importlib.import_module("app.services.jobs")
        self.storage = importlib.import_module("app.services.storage_service")
        for attribute in ("JOBS", "TASKS", "JOB_RESULTS", "SUBSCRIBERS", "_INSPECTION_DATASETS"):
            self.patches.enter_context(patch.object(self.jobs, attribute, {}))
        self.patches.enter_context(patch.object(self.jobs, "LIVE_SUBSCRIBERS", set()))
        self.patches.enter_context(patch.object(self.jobs, "LIVE_SEQUENCE", 0))
        self.patches.enter_context(patch.object(self.jobs, "add_log"))
        self.patches.enter_context(patch.object(self.jobs, "inspect_sample", self.adapter.inspect_sample))
        self.patches.enter_context(patch.object(self.storage.statistics_service, "record"))
        self.record = self.storage.statistics_service.record
        # Exercise the real enqueue_store/statistics path without saving images
        # for healthy fixtures. Failed inputs must skip this function entirely.
        self.optimize = self.patches.enter_context(patch.object(self.storage, "_enqueue_images", return_value=[]))
        self.patches.enter_context(patch.object(self.jobs, "enqueue_store", self.storage.enqueue_store))
        self.queue = asyncio.Queue()
        self.jobs.LIVE_SUBSCRIBERS.add(self.queue)
        self.samples = []
        for lens in range(1, 4):
            images = {}
            for channel in CHANNELS:
                path = self.root / f"lens-{lens}.{channel}.tif"
                Image.new("L", (10, 12), lens * 10).save(path)
                images[channel] = ImageRecord(channel=channel, filename=path.name,
                    absolute_path=str(path), relative_path=path.name)
            self.samples.append(SampleRecord(id=f"lens-{lens}", position=lens, wt_index=1,
                category="fixture", base_name=f"lens-{lens}", metadata=FilenameMetadata(), images=images))
        self.manifest = DatasetManifest(id="failed-lens-isolation", name="Failed lens isolation",
            source_type="local-path", source_path=str(self.root), created_at=datetime.now(timezone.utc),
            sample_count=3, image_count=12, categories={"fixture": 3}, channels={channel: 3 for channel in CHANNELS},
            samples=self.samples)
        from app.services.catalog import save_manifest
        save_manifest(self.manifest)
        self.bridge_calls = []
        owner = self

        class ValidatingBridge:
            version = "fixture-only-no-halcon"

            def inspect_lens(self, images: dict[str, str]) -> dict:
                owner.bridge_calls.append(dict(images))
                for path in images.values():
                    with Image.open(path) as image:
                        image.verify()
                return {"status": "OK", "defects": [], "measurements": {"camera_count": 4}}

        self.patches.enter_context(patch.object(self.adapter, "BRIDGE", ValidatingBridge()))

    def tearDown(self) -> None:
        self.patches.close()
        self.temporary.cleanup()

    async def run_batch(self, channels: list[str] | None = None):
        job = self.jobs.new_job(self.manifest.id, 3)
        await self.jobs.run_job(job.id, channels, None, 0)
        return job, self.jobs.get_results(self.manifest.id)

    def assert_error_completion(self, job, rows: list[dict], message: str) -> None:
        self.assertEqual(job.status, "completed", job.error)
        self.assertEqual(job.completed, 3)
        self.assertIsNone(job.error)
        self.assertEqual([row["sample_id"] for row in rows], [sample.id for sample in self.samples])
        self.assertEqual([row["status"] for row in rows], ["OK", "WARN", "OK"])
        self.assertEqual(job.summary, {"OK": 2, "NOK": 0, "WARN": 1, "yield": 66.67})
        failed = rows[1]
        self.assertEqual([defect["name"] for defect in failed["defects"]], ["Inspection error (TEST_ERROR)"])
        self.assertTrue(all(row["status"] == "WARN" for row in failed["channels"]))
        self.assertTrue(all(row["engine"] == "inspection-error" for row in failed["channels"]))
        self.assertTrue(all(row["measurements"]["error_code"] == "TEST_ERROR" for row in failed["channels"]))
        self.assertTrue(all(message in row["measurements"]["inspection_error"] for row in failed["channels"]))
        self.assertEqual(self.record.call_count, 3)
        self.assertEqual(self.record.call_args_list[1].args[0].sample_id, self.samples[1].id)
        self.assertEqual(self.record.call_args_list[1].args[0].status, "WARN")
        self.assertEqual([call.args[1].id for call in self.optimize.call_args_list], ["lens-1", "lens-3"])
        events = [self.queue.get_nowait() for _ in range(self.queue.qsize())]
        self.assertEqual([event["type"] for event in events], ["started", "progress", "result",
            "progress", "result", "progress", "result", "completed"])
        self.assertEqual([event["result"] for event in events if event["type"] == "result"], rows)
        self.assertEqual(self.jobs.live_snapshot()["results"], rows)

    async def test_corrupt_middle_image_is_recorded_published_and_next_lens_runs(self) -> None:
        corrupt = Path(self.samples[1].images["d"].absolute_path)
        corrupt.write_bytes(b"not a TIFF image")
        job, rows = await self.run_batch()
        self.assert_error_completion(job, rows, "UnidentifiedImageError")
        self.assertEqual(len(self.bridge_calls), 3)
        self.assertEqual(corrupt.read_bytes(), b"not a TIFF image")
        self.assertEqual([row["channel"] for row in rows[1]["channels"]], list(CHANNELS))
        self.assertEqual([row["image_path"] for row in rows[1]["channels"]],
            [self.samples[1].images[channel].absolute_path for channel in CHANNELS])

    async def test_missing_middle_file_is_an_error_without_calling_native_for_that_lens(self) -> None:
        Path(self.samples[1].images["p"].absolute_path).unlink()
        job, rows = await self.run_batch()
        self.assert_error_completion(job, rows, "does not exist")
        self.assertEqual(len(self.bridge_calls), 2)

    async def test_native_error_with_filtered_views_remains_visible_and_continues(self) -> None:
        healthy_bridge = self.adapter.BRIDGE
        owner = self

        class NativeErrorBridge:
            version = "fixture-only-no-halcon"

            def inspect_lens(self, images: dict[str, str]) -> dict:
                if images["h"] == owner.samples[1].images["h"].absolute_path:
                    return {"status": "OK", "defects": [], "error": "HALCON could not read this frame"}
                return healthy_bridge.inspect_lens(images)

        with patch.object(self.adapter, "BRIDGE", NativeErrorBridge()):
            job, rows = await self.run_batch(["p"])
        self.assert_error_completion(job, rows, "HALCON could not read this frame")
        self.assertEqual([row["channel"] for row in rows[1]["channels"]], ["p"])
        self.assertEqual(len(rows[1]["channels"][0]["defects"]), 1)

    async def test_healthy_storage_failure_stops_job_instead_of_becoming_an_image_error(self) -> None:
        self.optimize.side_effect = OSError("Storage drive is full")
        job, rows = await self.run_batch()
        self.assertEqual(job.status, "failed")
        self.assertIn("Storage drive is full", job.error)
        self.assertEqual(len(self.bridge_calls), 1)
        self.assertEqual(job.completed, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "OK")
        self.assertEqual(self.jobs.JOB_RESULTS[job.id], [])
        self.assertFalse(any(event["type"] == "result" for event in list(self.queue._queue)))

    async def test_failed_lens_result_write_failure_stops_before_next_lens(self) -> None:
        target = self.jobs._result_file(self.manifest.id)
        job = self.jobs.new_job(self.manifest.id, 3)
        class ReadFailureBridge:
            version = "fixture-only-no-halcon"

            def inspect_lens(self, images: dict[str, str]) -> dict:
                target.unlink()
                target.mkdir()
                return {"status": "OK", "defects": [], "error": "Input failed"}

        with patch.object(self.adapter, "BRIDGE", ReadFailureBridge()):
            await self.jobs.run_job(job.id, None, None, 0)
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.completed, 0)
        self.assertEqual(self.record.call_count, 0)
        self.assertEqual(self.jobs.JOB_RESULTS[job.id], [])
        self.assertFalse(any(event["type"] == "result" for event in list(self.queue._queue)))

    async def test_cancel_during_failed_frame_commits_only_current_error_then_stops(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def blocked_failure(*args):
            entered.set()
            if not release.wait(timeout=3):
                raise AssertionError("Test did not release the worker")
            raise RuntimeError("Bad current lens")

        job = self.jobs.new_job(self.manifest.id, 3)
        with patch.object(self.jobs, "inspect_sample", blocked_failure):
            task = asyncio.create_task(self.jobs.run_job(job.id, None, None, 0))
            try:
                for _ in range(1000):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.001)
                self.assertTrue(entered.is_set())
                self.jobs.cancel_job(job.id)
            finally:
                release.set()
                await task
        self.assertEqual(job.status, "cancelled")
        self.assertEqual(job.completed, 1)
        self.assertEqual(self.jobs.get_results(self.manifest.id)[0]["status"], "WARN")
        self.assertEqual(self.record.call_count, 1)

    async def test_task_cancellation_is_not_swallowed_when_worker_also_fails(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def blocked_failure(*args):
            entered.set()
            if not release.wait(timeout=3):
                raise AssertionError("Test did not release the worker")
            raise RuntimeError("Worker failed while cancellation was pending")

        job = self.jobs.new_job(self.manifest.id, 3)
        with patch.object(self.jobs, "inspect_sample", blocked_failure):
            task = asyncio.create_task(self.jobs.run_job(job.id, None, None, 0))
            try:
                for _ in range(1000):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.001)
                self.assertTrue(entered.is_set())
                task.cancel()
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(self.jobs.get_results(self.manifest.id), [])
        self.assertEqual(self.record.call_count, 0)
        self.assertEqual(self.jobs.JOB_RESULTS[job.id], [])


if __name__ == "__main__":
    unittest.main()
