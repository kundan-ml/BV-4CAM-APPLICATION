"""Isolated four-illumination and serial frame-transaction regression tests.

These fixtures never load a native HALCON library, start a real inspection,
or write to the application's history/storage.
"""
from __future__ import annotations

import asyncio
import importlib
import io
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.models.schemas import (
    DatasetManifest,
    FilenameMetadata,
    ImageRecord,
    RunInspectionRequest,
    SampleRecord,
)
from fastapi import UploadFile
from PIL import Image

CHANNELS = ("h", "d", "n", "p")


class FakeBridge:
    version = "test-only-no-halcon"

    def __init__(self, result: object):
        self.result = result
        self.calls: list[dict[str, str]] = []

    def inspect_lens(self, images: dict[str, str]) -> object:
        self.calls.append(dict(images))
        return deepcopy(self.result)


class IsolatedFrameFixture:
    """Select disposable storage before any inspection service is imported."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="frame-inspection-tests-")
        self.root = Path(self.temporary.name)
        self.patches = ExitStack()
        self.patches.enter_context(patch.object(settings, "storage_root", self.temporary.name))
        self.patches.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        self.adapter = importlib.import_module("app.services.halcon_adapter")
        from app.models.auth import UserSession
        from app.services import system_state
        self.patches.enter_context(patch.object(system_state, "SESSION", UserSession(username="frame-fixture",role="Operator",logged_in=True)))
        self.bridge = FakeBridge({"status": "OK", "defects": [], "measurements": {}})
        self.patches.enter_context(patch.object(self.adapter, "BRIDGE", self.bridge))
        self.quads = [self.make_quad(index) for index in range(1, 6)]

    def tearDown(self) -> None:
        self.patches.close()
        self.temporary.cleanup()

    def make_quad(self, lens: int) -> dict[str, str]:
        paths = {}
        for index, channel in enumerate(CHANNELS):
            target = self.root / f"lens-{lens}.{channel}.bmp"
            Image.new("L", (12, 10), lens * 10 + index).save(target)
            paths[channel] = str(target)
        return paths

    def sample(self, images: dict[str, str] | None = None) -> SampleRecord:
        paths = self.quads[0] if images is None else images
        return SampleRecord(
            id="fixture-lens", position=1, wt_index=1, category="fixture",
            base_name="lens-1", metadata=FilenameMetadata(),
            images={channel: ImageRecord(
                channel=channel, filename=Path(path).name,
                absolute_path=path, relative_path=Path(path).name,
            ) for channel, path in paths.items()},
        )


class FrameAdapterTests(IsolatedFrameFixture, unittest.TestCase):
    def test_each_quad_is_one_call_with_deterministic_channel_paths(self) -> None:
        expected = {
            "status": "NOK",
            "defects": [{"name": "Defect: Bubble", "confidence": 1.0}],
            "measurements": {"algorithm_ms": 12.5},
        }
        self.bridge.result = expected
        for paths in self.quads[:3]:
            # Deliberately submit a differently ordered dictionary: the
            # native inputs must still refer to the right illumination.
            submitted = {channel: paths[channel] for channel in reversed(CHANNELS)}
            result = self.adapter.inspect_frame_paths(submitted)
            self.assertEqual(result["status"], "NOK")
            self.assertEqual(result["defects"][0]["name"], "Defect: Bubble")
            self.assertEqual(result["measurements"]["algorithm_ms"], 12.5)
        self.assertEqual(len(self.bridge.calls), 3)
        self.assertEqual(self.bridge.calls, self.quads[:3])

    def test_incomplete_quad_is_rejected_before_bridge(self) -> None:
        incomplete = {channel: self.quads[0][channel] for channel in CHANNELS if channel != "p"}
        with self.assertRaises((ValueError, RuntimeError)):
            self.adapter.inspect_frame_paths(incomplete)
        with self.assertRaises((ValueError, RuntimeError)):
            self.adapter.inspect_sample(self.sample(incomplete))
        self.assertEqual(self.bridge.calls, [])

    def test_missing_image_file_is_rejected_before_bridge(self) -> None:
        paths = dict(self.quads[0])
        paths["n"] = str(self.root / "missing.n.bmp")
        with self.assertRaises((ValueError, RuntimeError, FileNotFoundError)):
            self.adapter.inspect_frame_paths(paths)
        self.assertEqual(self.bridge.calls, [])

    def test_unknown_requested_channel_is_rejected_not_reported_as_ok(self) -> None:
        for requested in (["unknown"], ["h", "unknown"]):
            with self.subTest(requested=requested):
                with self.assertRaises((ValueError, RuntimeError)):
                    self.adapter.inspect_sample(self.sample(), requested)
        self.assertEqual(self.bridge.calls, [])

    def test_invalid_native_results_fail_closed(self) -> None:
        malformed = [
            {},
            {"status": "OK"},
            {"defects": []},
            {"status": "INVALID", "defects": []},
            {"status": "NOK", "defects": "not a defect list"},
            {"status": "NOK", "defects": [{}]},
            {"status": "NOK", "defects": [{"name": "Bubble", "confidence": "invalid"}]},
            {"status": "OK", "defects": [], "error": "algorithm failed"},
        ]
        for raw in malformed:
            with self.subTest(raw=raw):
                self.bridge.result = raw
                with self.assertRaises((ValueError, RuntimeError)):
                    self.adapter.inspect_frame_paths(self.quads[0])

    def test_all_illumination_outputs_preserve_real_defects_once(self) -> None:
        self.bridge.result = {
            "status": "NOK",
            "defects": [
                {"name": "Defect: Bubble", "confidence": 1.0, "bbox_xywh_norm": [.1, .2, .1, .1]},
                {"name": "Defect: Surface Imperfection", "confidence": 1.0, "channel": "p"},
                {"name": "Defect: Particle Inclusion", "confidence": .9, "channel": "d"},
            ],
            "measurements": {"width_px": 12, "height_px": 10, "camera_count": 4},
        }
        rows = self.adapter.inspect_sample(self.sample())
        self.assertEqual([row.channel for row in rows], list(CHANNELS))
        self.assertEqual({row.status for row in rows}, {"NOK"})
        defects = [defect for row in rows for defect in row.defects]
        self.assertEqual(len(defects), 3)
        self.assertEqual(
            {defect.name for defect in defects},
            {"Defect: Bubble", "Defect: Surface Imperfection", "Defect: Particle Inclusion"},
        )
        self.assertEqual(len(self.bridge.calls), 1)

    def test_filtered_channel_retains_other_channel_defects_once_with_source_tag(self) -> None:
        self.bridge.result = {
            "status": "NOK",
            "defects": [
                {"name": "Defect: Bubble", "confidence": 1.0},
                {"name": "Defect: Surface Imperfection", "confidence": 1.0, "channel": "p"},
                {"name": "Defect: Particle Inclusion", "confidence": .9, "channel": "d"},
            ],
        }
        rows = self.adapter.inspect_sample(self.sample(), ["h"])
        self.assertEqual([row.channel for row in rows], ["h"])
        self.assertEqual(rows[0].status, "NOK")
        defects = rows[0].defects
        self.assertEqual(len(defects), 3)
        self.assertEqual(
            [(defect.name, defect.channel) for defect in defects],
            [("Defect: Bubble", None), ("Defect: Surface Imperfection", "p"), ("Defect: Particle Inclusion", "d")],
        )
        self.assertEqual(self.bridge.calls, [self.quads[0]])


class FrameTransactionTests(IsolatedFrameFixture, unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_callers_commit_each_lens_before_the_next_execution(self) -> None:
        coordinator = importlib.import_module("app.services.frame_inspection")
        events: list[tuple[str, str, int]] = []
        guard = threading.Lock()
        active = 0
        maximum = 0

        def native_call(style: str, lens: int, paths: dict[str, str]) -> dict:
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
                events.append(("infer", style, lens))
            try:
                return self.adapter.inspect_frame_paths(paths)
            finally:
                with guard:
                    active -= 1
                    events.append(("inferred", style, lens))

        async def inspect(style: str, indexes: list[int]) -> list[dict]:
            results = []
            for index in indexes:
                async with coordinator.frame_transaction():
                    result = await coordinator.run_frame_step(native_call, style, index, self.quads[index])
                    events.append(("persist", style, index))
                    # Deliberately yield during commit. The next API/batch
                    # caller must wait for storage and publication too.
                    await asyncio.sleep(.01)
                    events.append(("store", style, index))
                    await asyncio.sleep(.01)
                    events.append(("publish", style, index))
                    results.append(result)
            return results

        outputs = await asyncio.gather(
            inspect("batch", [0, 1, 2]),
            inspect("manual", [3]),
            inspect("frame-api", [4]),
        )
        self.assertEqual(maximum, 1)
        self.assertEqual([len(rows) for rows in outputs], [3, 1, 1])
        self.assertEqual(len(self.bridge.calls), 5)
        self.assertTrue(all(result["status"] == "OK" for rows in outputs for result in rows))
        for offset in range(0, len(events), 5):
            frame = events[offset:offset + 5]
            self.assertEqual([event[0] for event in frame], ["infer", "inferred", "persist", "store", "publish"])
            self.assertEqual(len({(event[1], event[2]) for event in frame}), 1)
        self.assertEqual(
            [event[2] for event in events if event[0] == "infer" and event[1] == "batch"],
            [0, 1, 2],
        )

    async def test_cancellation_does_not_unlock_while_native_worker_is_running(self) -> None:
        coordinator = importlib.import_module("app.services.frame_inspection")
        entered = threading.Event()
        release = threading.Event()
        worker_finished = threading.Event()
        events = []

        def blocked_worker() -> str:
            events.append("first started")
            entered.set()
            if not release.wait(timeout=3):
                raise AssertionError("Test failed to release its native worker")
            events.append("first finished")
            worker_finished.set()
            return "first result"

        async def first_caller() -> str:
            async with coordinator.frame_transaction():
                return await coordinator.run_frame_step(blocked_worker)

        async def second_caller() -> str:
            async with coordinator.frame_transaction():
                self.assertTrue(worker_finished.is_set())
                events.append("second started")
                return await coordinator.run_frame_step(lambda: "second result")

        first = asyncio.create_task(first_caller())
        second = None
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(.001)
            self.assertTrue(entered.is_set())
            first.cancel()
            second = asyncio.create_task(second_caller())
            await asyncio.sleep(.025)
            # A second disconnect/cancellation signal must not let the
            # awaiting coroutine abandon its still-running native thread.
            first.cancel()
            await asyncio.sleep(.025)
            self.assertFalse(first.done(), "Cancellation released an executing native frame")
            self.assertFalse(second.done(), "Another caller entered before the native frame finished")
            self.assertEqual(events, ["first started"])
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertEqual(await second, "second result")
            self.assertEqual(events, ["first started", "first finished", "second started"])
        finally:
            release.set()
            await asyncio.gather(first, *([second] if second is not None else []), return_exceptions=True)

    async def test_actual_batch_manual_and_frame_endpoints_share_commit_boundary(self) -> None:
        """Exercise real endpoint/job orchestration, replacing only HALCON/storage."""
        from app.api import routes
        from app.services import jobs
        from app.services.catalog import save_manifest

        batch_samples = [self.sample(self.quads[index]).model_copy(update={
            "id": f"batch-{index + 1}", "position": index + 1,
        }) for index in range(3)]
        manual_sample = self.sample(self.quads[3]).model_copy(update={"id": "manual-lens"})

        def manifest(identifier: str, samples: list[SampleRecord]) -> DatasetManifest:
            return DatasetManifest(
                id=identifier, name="Isolated frame integration", source_type="local-path",
                source_path=str(self.root), created_at=datetime.now(timezone.utc),
                sample_count=len(samples), image_count=4 * len(samples),
                categories={"fixture": len(samples)}, channels={channel: len(samples) for channel in CHANNELS},
                samples=samples,
            )

        batch_manifest = manifest("frame-integration-batch", batch_samples)
        manual_manifest = manifest("frame-integration-manual", [manual_sample])
        save_manifest(batch_manifest)
        save_manifest(manual_manifest)
        events: list[tuple[str, str]] = []
        events_lock = threading.Lock()
        first_entered = threading.Event()
        release_first = threading.Event()
        active = 0
        maximum = 0
        calls: list[dict[str, str]] = []

        def label_for(paths: dict[str, str]) -> str:
            bright_path = Path(paths["h"])
            for index, quad in enumerate(self.quads[:4]):
                if str(bright_path) == quad["h"]:
                    return f"batch-{index + 1}" if index < 3 else "manual-lens"
            self.assertTrue(bright_path.parent.name.startswith("lens-frame-"))
            return "frame-api"

        class RecordingBridge:
            version = "test-only-no-halcon"

            def inspect_lens(bridge_self, paths: dict[str, str]) -> dict:
                nonlocal active, maximum
                label = label_for(paths)
                with events_lock:
                    active += 1
                    maximum = max(maximum, active)
                    calls.append(dict(paths))
                    events.append(("infer", label))
                try:
                    if label == "batch-1":
                        first_entered.set()
                        if not release_first.wait(timeout=3):
                            raise AssertionError("Test did not release the first native call")
                    return {"status": "OK", "defects": [], "measurements": {
                        "width_px": 12, "height_px": 10, "camera_count": 4,
                    }}
                finally:
                    with events_lock:
                        active -= 1
                        events.append(("inferred", label))

        def store(_manifest, sample, _result) -> list:
            with events_lock:
                events.append(("store", sample.id))
            time.sleep(.015)
            with events_lock:
                events.append(("stored", sample.id))
            return []

        original_publish = jobs.publish

        async def publish(job_id: str, payload: dict) -> None:
            await original_publish(job_id, payload)
            if payload["type"] == "result":
                events.append(("published", payload["result"]["sample_id"]))

        async def manual_endpoint():
            response = await routes.inspect_one(manual_manifest.id, manual_sample.id, RunInspectionRequest())
            events.append(("responded", "manual-lens"))
            return response

        uploads = [UploadFile(filename=Path(self.quads[4][channel]).name,
                              file=io.BytesIO(Path(self.quads[4][channel]).read_bytes())) for channel in CHANNELS]

        async def frame_endpoint():
            response = await routes.inspect_frame(
                bright_field=uploads[0], dark_field=uploads[1],
                spot=uploads[2], phase_contrast=uploads[3],
            )
            events.append(("responded", "frame-api"))
            return response

        tasks: list[asyncio.Task] = []
        with ExitStack() as isolation:
            for attribute in ("JOBS", "TASKS", "JOB_RESULTS", "_INSPECTION_DATASETS"):
                isolation.enter_context(patch.object(jobs, attribute, {}))
            isolation.enter_context(patch.object(jobs, "LIVE_SEQUENCE", 0))
            isolation.enter_context(patch.object(jobs, "SUBSCRIBERS", {}))
            isolation.enter_context(patch.object(jobs, "LIVE_SUBSCRIBERS", set()))
            isolation.enter_context(patch.object(jobs, "add_log"))
            isolation.enter_context(patch.object(jobs, "publish", publish))
            isolation.enter_context(patch.object(jobs, "enqueue_store", store))
            isolation.enter_context(patch.object(routes.storage_service, "enqueue_store", store))
            recording_bridge = RecordingBridge()
            isolation.enter_context(patch.object(self.adapter, "BRIDGE", recording_bridge))
            isolation.enter_context(patch.object(routes, "BRIDGE", recording_bridge))
            job = jobs.new_job(batch_manifest.id, 3)
            try:
                tasks.append(asyncio.create_task(jobs.run_job(job.id, None, None, 0)))
                for _ in range(1000):
                    if first_entered.is_set():
                        break
                    await asyncio.sleep(.001)
                self.assertTrue(first_entered.is_set())
                tasks.extend([asyncio.create_task(manual_endpoint()), asyncio.create_task(frame_endpoint())])
                await asyncio.sleep(.025)
                self.assertEqual(events, [("infer", "batch-1")])
                release_first.set()
                _, manual_result, frame_result = await asyncio.gather(*tasks)
                self.assertEqual(job.status, "completed", job.error)
                self.assertEqual(job.completed, 3)
                self.assertEqual(manual_result.sample_id, "manual-lens")
                self.assertEqual(frame_result["status"], "OK")
                self.assertEqual(maximum, 1)
                self.assertEqual(len(calls), 5)
                self.assertEqual(len(jobs.get_results(batch_manifest.id)), 3)
                self.assertEqual(
                    [event[1] for event in events if event[0] == "published"],
                    ["batch-1", "batch-2", "batch-3"],
                )
                for offset, (kind, label) in enumerate(events):
                    if kind != "infer":
                        continue
                    next_infer = next((index for index in range(offset + 1, len(events)) if events[index][0] == "infer"), len(events))
                    current_events = events[offset:next_infer]
                    self.assertTrue(all(event_label == label for _, event_label in current_events), current_events)
                    expected = ["infer", "inferred", "responded"] if label == "frame-api" else [
                        "infer", "inferred", "store", "stored", "responded" if label == "manual-lens" else "published",
                    ]
                    self.assertEqual([event_kind for event_kind, _ in current_events], expected)
                self.assertTrue(all(path.exists() for quad in self.quads for path in map(Path, quad.values())))
                self.assertFalse(any(self.root.glob("lens-frame-*")), "Frame upload temporary files were not cleaned")
            finally:
                release_first.set()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                for upload in uploads:
                    await upload.close()


if __name__ == "__main__":
    unittest.main()
