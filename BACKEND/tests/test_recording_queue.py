"""Queued export regressions. Disposable images/storage; no native HALCON calls."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.core.config import settings
from app.core.workers import shutdown_workers
from app.models.auth import UserSession
from app.models.datasets import (
    DatasetManifest,
    FilenameMetadata,
    ImageRecord,
    SampleRecord,
)
from app.models.inspection import ChannelInspection, DefectPrediction, SampleInspection
from app.models.storage import ImageFilterSettings, StorageRuntime
from app.recording.export import RecordingRequest, export_lens
from app.recording.queue import RecordingQueue, empty_counts


class RecordingQueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="queued-recording-")
        self.root = Path(self.temporary.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(settings, "storage_root", str(self.root)))
        self.stack.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        from app.services import storage_service, system_state

        self.storage, self.state = storage_service, system_state
        self.stack.enter_context(patch.object(self.storage, "_recording_queue", None))
        self.stack.enter_context(
            patch.object(self.storage.statistics_service, "record")
        )
        self.stack.enter_context(
            patch.object(self.state, "STORAGE_RUNTIME", StorageRuntime())
        )
        self.stack.enter_context(
            patch.object(self.state, "SESSION", UserSession(username="fixture"))
        )
        self.stack.enter_context(
            patch.object(
                self.state,
                "IMAGE_FILTERS",
                ImageFilterSettings(
                    # Use the supported storage-root-relative destination.
                    # Windows CI's disposable directory is normally on C:;
                    # an explicit absolute C: recording target is intentionally
                    # rejected by production validation, even in unit tests.
                    storage_path="output",
                    image_count=100,
                    storage_information="Original recording description",
                ),
            )
        )
        images = {}
        for channel in ("h", "d", "n", "p"):
            source = self.root / f"source.{channel}.png"
            Image.new("RGB", (80, 60), (90, 100, 110)).save(source)
            images[channel] = ImageRecord(
                channel=channel,
                filename=source.name,
                absolute_path=str(source),
                relative_path=source.name,
            )
        self.sample = SampleRecord(
            id="lens-1",
            position=1,
            category="fixture",
            base_name="test-lens",
            metadata=FilenameMetadata(),
            images=images,
        )
        self.manifest = DatasetManifest(
            id="queued-fixture",
            name="Queue fixture",
            source_type="upload",
            source_path=str(self.root),
            created_at=datetime.now(timezone.utc),
            sample_count=1,
            image_count=4,
            categories={},
            channels={},
            samples=[self.sample],
        )
        self.defect = DefectPrediction(
            name="Surface",
            confidence=1,
            channel="h",
            bbox_xywh_norm=[0.2, 0.2, 0.4, 0.4],
        )
        self.result = SampleInspection(
            dataset_id=self.manifest.id,
            sample_id=self.sample.id,
            position=1,
            wt_index=1,
            category="fixture",
            status="NOK",
            channels=[],
            defects=[self.defect],
            created_at=datetime.now(timezone.utc),
        )
        self.releases: list[threading.Event] = []

    def tearDown(self):
        for release in self.releases:
            release.set()
        self.storage.shutdown_recording()
        shutdown_workers()
        self.stack.close()
        self.temporary.cleanup()

    def blocked_queue(self, capacity=2048):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)

        def writer(request, staging):
            entered.set()
            if not release.wait(8):
                raise TimeoutError("Test did not release image writer")
            export_lens(request, staging)

        queue = self.storage.start_recording_worker()
        queue.writer, queue.capacity = writer, capacity
        return queue, entered, release

    def wait_for(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail("Background recording condition timed out")
            time.sleep(0.005)

    def test_relative_fixture_destination_stays_inside_disposable_storage(self):
        self.assertEqual(self.state.IMAGE_FILTERS.storage_path, "output")
        self.assertFalse(Path(self.state.IMAGE_FILTERS.storage_path).is_absolute())
        self.assertEqual(
            self.storage._target_root(create=False).resolve(),
            (self.root / "output").resolve(),
        )
        self.storage.validate_start()

    def test_explicit_c_drive_destinations_remain_rejected_before_recording(self):
        for destination in ("C:/Production", "c:/recordings", r"C:\Production"):
            with self.subTest(destination=destination):
                self.state.IMAGE_FILTERS.storage_path = destination
                with self.assertRaisesRegex(ValueError, "outside the C:"):
                    self.storage.start()
                self.assertFalse(self.state.STORAGE_RUNTIME.active)
                self.assertIsNone(self.storage._recording_queue)
        self.assertFalse((self.root / "output").exists())

    def test_slow_writer_does_not_block_next_inference_or_live_publication(self):
        from app.services import jobs
        from app.services.catalog import save_manifest

        self.storage.start()
        queue, entered, release = self.blocked_queue()
        samples = [
            self.sample.model_copy(update={"id": f"lens-{i}", "position": i})
            for i in range(1, 4)
        ]
        manifest = self.manifest.model_copy(
            update={"samples": samples, "sample_count": 3, "image_count": 12}
        )
        save_manifest(manifest)
        calls = []

        def inspect(sample, _channels):
            calls.append((sample.id, threading.current_thread().name))
            return [
                ChannelInspection(
                    channel="h",
                    image_path=sample.images["h"].absolute_path,
                    status="NOK",
                    defects=[self.defect],
                    engine="test-only",
                    elapsed_ms=1,
                )
            ]

        async def run():
            job = jobs.new_job(manifest.id, 3)
            await asyncio.wait_for(jobs.run_job(job.id, None, None, 0), timeout=4)
            return job

        with ExitStack() as isolated:
            for attr in (
                "JOBS",
                "TASKS",
                "JOB_RESULTS",
                "SUBSCRIBERS",
                "_INSPECTION_DATASETS",
            ):
                isolated.enter_context(patch.object(jobs, attr, {}))
            isolated.enter_context(patch.object(jobs, "LIVE_SUBSCRIBERS", set()))
            isolated.enter_context(patch.object(jobs, "LIVE_SEQUENCE", 0))
            isolated.enter_context(patch.object(jobs, "inspect_sample", inspect))
            job = asyncio.run(run())
            self.assertTrue(entered.wait(1))
            # Writer 1 is deliberately still blocked: all three HALCON calls
            # and live results must already be complete and ordered.
            self.assertFalse(release.is_set())
            self.assertEqual(job.status, "completed", job.error)
            self.assertEqual(job.completed, 3)
            self.assertEqual(
                [row["sample_id"] for row in jobs.live_snapshot()["results"]],
                [s.id for s in samples],
            )
            self.assertEqual([name for name, _ in calls], [s.id for s in samples])
            self.assertTrue(all("bv4cam-inference" in thread for _, thread in calls))
            self.assertEqual(queue.pending(), 3)
            self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
        release.set()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 3)
        self.assertEqual(len(list((self.root / "output").rglob("*.json"))), 12)

    def test_slow_original_copy_does_not_block_inspection_or_count_toward_recording(self):
        from app.services import jobs
        from app.services.catalog import save_manifest
        from app.recording.export import export_inspection_images

        prefix = "4e2b70d714ffa3d2_"
        for image in self.sample.images.values():
            source = Path(image.absolute_path)
            prefixed = source.rename(source.with_name(prefix + source.name))
            image.absolute_path = str(prefixed)
            image.filename = prefixed.name

        samples = [
            self.sample.model_copy(update={"id": f"lens-{i}", "position": i})
            for i in range(1, 3)
        ]
        manifest = self.manifest.model_copy(update={"samples": samples, "sample_count": 2})
        save_manifest(manifest)
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        chosen = self.root / "original-output"

        def copy(target, images):
            entered.set()
            if not release.wait(6):
                raise TimeoutError("Original image writer was not released")
            export_inspection_images(target, images)

        async def inspect():
            job = jobs.new_job(manifest.id, 2)
            await asyncio.wait_for(jobs.run_job(job.id, None, None, 0), 4)
            return job

        with ExitStack() as isolated:
            for attr in ("JOBS", "TASKS", "JOB_RESULTS", "SUBSCRIBERS", "_INSPECTION_DATASETS"):
                isolated.enter_context(patch.object(jobs, attr, {}))
            isolated.enter_context(patch.object(jobs, "LIVE_SUBSCRIBERS", set()))
            isolated.enter_context(patch.object(jobs, "LIVE_SEQUENCE", 0))
            isolated.enter_context(patch.object(jobs, "inspect_sample", return_value=[
                ChannelInspection(channel="h", image_path=self.sample.images["h"].absolute_path,
                                  status="OK", defects=[], engine="test-only", elapsed_ms=1)
            ]))
            isolated.enter_context(patch("app.recording.queue.export_inspection_images", side_effect=copy))
            isolated.enter_context(patch.object(self.state.SYSTEM_SETTINGS, "output_directory", str(chosen)))
            try:
                job = asyncio.run(inspect())
                self.assertTrue(entered.wait(1))
                self.assertEqual(job.status, "completed", job.error)
                self.assertEqual(job.completed, 2)
                self.assertEqual(self.storage.pending_recordings(), 2)
                # Retrying admission for this lens must reuse its pending slot.
                result = self.result.model_copy(update={"status": "OK", "defects": []})
                self.storage.enqueue_inspection_images(samples[0], result, job.started_at, job.id)
                self.assertEqual(self.storage.pending_recordings(), 2)
                self.state.SYSTEM_SETTINGS.output_directory = str(self.root / "changed")
            finally:
                release.set()
                self.storage.shutdown_recording()

        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
        saved = list((chosen / "Inspection Images").rglob("*.png"))
        self.assertEqual(len(saved), 8)
        by_name = {file.name: file for file in saved}
        for image in self.sample.images.values():
            source = Path(image.absolute_path)
            original = source.with_name(source.name.removeprefix(prefix))
            duplicate = original.with_stem(f"{original.stem}_2").name
            for filename in (original.name, duplicate):
                file = by_name[filename]
                self.assertEqual(file.parent.name, "good")
                self.assertEqual(file.read_bytes(), source.read_bytes())
        self.assertFalse((self.root / "changed").exists())

    def test_recording_removes_inherited_lens_ids_from_saved_names(self):
        prefix = "4e2b70d714ffa3d2_"
        names = {image.filename for image in self.sample.images.values()}
        for image in self.sample.images.values():
            image.filename = prefix + image.filename
        self.storage.start()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.storage.shutdown_recording()
        output = self.root / "output"
        self.assertEqual({path.name for path in output.rglob("raw/*")}, names)
        self.assertEqual(
            {path.name for path in output.rglob("defects/*.png")},
            {str(Path(name).with_suffix(".png")) for name in names},
        )

    def test_recording_filter_indexes_the_legend_once_and_refreshes_after_edit(self):
        from app.persistence.files import replace_bytes
        from app.recording import filters
        from app.services import status_legend

        path = self.root / "legend.json"

        def write_legend(key):
            replace_bytes(path, json.dumps({"defects": [{"key": key, "match_terms": ["surface"]}]}).encode())

        with patch.object(status_legend, "STATUS_LEGEND_PATH", path), patch.object(
            filters, "get_status_legend", wraps=filters.get_status_legend,
        ) as read:
            write_legend("old")
            for _ in range(4):
                self.assertIn("old", filters._selected_defect_keys(self.result))
            self.assertEqual(read.call_count, 1)
            write_legend("new")
            self.assertIn("new", filters._selected_defect_keys(self.result))
            self.assertEqual(read.call_count, 2)

    def test_stop_keeps_accepted_frames_and_frozen_destination_metadata(self):
        self.storage.start()
        queue, entered, release = self.blocked_queue()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        self.storage.stop()
        self.state.IMAGE_FILTERS.storage_path = str(self.root / "different-target")
        self.state.SESSION.username = "different-user"
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertEqual(queue.pending(), 1)
        release.set()
        self.storage.shutdown_recording()
        self.assertFalse((self.root / "different-target").exists())
        sidecars = list((self.root / "output").rglob("*.json"))
        self.assertEqual(len(sidecars), 4)
        for sidecar in sidecars:
            metadata = json.loads(sidecar.read_text())
            self.assertEqual(metadata["user"], "fixture")
            self.assertEqual(
                metadata["storage_information"], "Original recording description"
            )
            self.assertEqual(len(metadata["overlay_defects"]), 1)
            annotated = sidecar.with_suffix(".png")
            with Image.open(annotated) as image:
                self.assertEqual(image.getpixel((16, 12)), (255, 82, 82))
        for channel, source in self.sample.images.items():
            # Search the raw subtree explicitly (raw PNG must not be overwritten
            # by the annotated PNG with the same filename).
            raw = next(
                p
                for p in (self.root / "output").rglob(f"*{channel}.png")
                if p.parent.name == "raw"
            )
            self.assertEqual(raw.read_bytes(), Path(source.absolute_path).read_bytes())

    def test_new_capture_does_not_inherit_previous_queued_run_counters(self):
        self.storage.start()
        queue, entered, release = self.blocked_queue()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        self.storage.stop()
        self.storage.start()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertEqual(queue.pending(), 2)
        release.set()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)
        self.assertEqual(len(list((self.root / "output").rglob("*.json"))), 8)

    def test_late_previous_window_completion_updates_total_not_current_quota(self):
        self.storage.start()
        queue, entered, release = self.blocked_queue()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        # Same capture, next recurring window; reset per-window reservations
        # as the schedule does, without changing the clock in other threads.
        runtime = self.state.STORAGE_RUNTIME
        with self.storage._lock:
            runtime.interval_index += 1
            runtime.window_key = "next-window"
            runtime.window_saved_lenses = 0
            runtime.position_counts = {}
            runtime.error_counts = {}
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertEqual(queue.pending(), 2)
        release.set()
        self.storage.shutdown_recording()
        self.assertEqual(runtime.saved_lenses, 2)
        self.assertEqual(runtime.saved_images, 8)
        self.assertEqual(runtime.window_saved_lenses, 1)
        self.assertEqual(runtime.position_counts, {"1": 1})

    def test_interrupted_completed_export_replays_without_duplicate_files_or_counts(
        self,
    ):
        self.storage.start()
        queue = self.storage.start_recording_worker()
        errors = []
        queue.on_error = errors.append

        def interrupted(request, staging):
            export_lens(request, staging)
            raise OSError(
                "Interrupted between image publication and queue acknowledgement"
            )

        queue.writer = interrupted
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.wait_for(lambda: bool(errors))
        self.storage.shutdown_recording()
        before = sorted(str(p) for p in (self.root / "output").rglob("*.json"))
        recovered = self.storage.start_recording_worker()
        self.wait_for(lambda: recovered.pending() == 0)
        self.storage.shutdown_recording()
        self.assertEqual(
            before, sorted(str(p) for p in (self.root / "output").rglob("*.json"))
        )
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)

    def test_failed_counter_mirror_recovers_from_committed_queue_ledger(self):
        self.storage.start()
        queue = self.storage.start_recording_worker()
        errors = []
        queue.on_error = errors.append
        queue.on_saved = lambda _: (_ for _ in ()).throw(
            OSError("Counter JSON unavailable")
        )
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.wait_for(lambda: bool(errors))
        self.assertEqual(queue.pending(), 0)
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
        self.storage.start_recording_worker()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)

    def test_total_and_per_position_quotas_reserve_pending_frames(self):
        for mode in ("total", "per-position"):
            with self.subTest(mode=mode):
                self.state.IMAGE_FILTERS.storage_mode = mode
                self.state.IMAGE_FILTERS.positions = [1]
                self.state.IMAGE_FILTERS.image_count = 2
                self.storage.start()
                queue, entered, release = self.blocked_queue()
                for _ in range(5):
                    self.storage.enqueue_store(self.manifest, self.sample, self.result)
                self.assertTrue(entered.wait(1))
                self.assertEqual(queue.pending(), 2)
                self.assertFalse(self.state.STORAGE_RUNTIME.active)
                self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
                release.set()
                self.storage.shutdown_recording()
                self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 2)
                self.assertEqual(self.state.STORAGE_RUNTIME.reason, "count reached")

    def test_per_error_quota_uses_reservations(self):
        self.state.IMAGE_FILTERS.storage_mode = "per-error"
        self.state.IMAGE_FILTERS.error_classes = ["Surface"]
        self.state.IMAGE_FILTERS.image_count = 1
        self.storage.start()
        queue, _, release = self.blocked_queue()
        for _ in range(3):
            self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertEqual(queue.pending(), 1)
        release.set()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.error_counts["Surface"], 1)

    def test_failure_retained_recovered_on_restart_without_duplicate_counts(self):
        self.storage.start()
        queue = self.storage.start_recording_worker()
        errors = []
        queue.on_error = errors.append
        queue.writer = lambda *_: (_ for _ in ()).throw(
            OSError("fixture disk unavailable")
        )
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.wait_for(lambda: bool(errors))
        self.assertEqual(queue.pending(), 1)
        self.assertIn("retained", errors[0])
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
        # Reopen the same durable queue with the real writer.
        recovered = self.storage.start_recording_worker()
        self.wait_for(lambda: recovered.pending() == 0)
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)
        self.storage.start_recording_worker()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)

    def test_full_queue_fails_explicitly_without_dropping_accepted_frame(self):
        self.storage.start()
        queue, entered, release = self.blocked_queue(capacity=1)
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(OSError, "queue full"):
            self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertEqual(queue.pending(), 1)
        release.set()
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)

    def test_explicit_retry_uses_same_destination_and_counts_each_lens_once(self):
        self.storage.start()
        queue = self.storage.start_recording_worker()
        errors = []
        queue.on_error = errors.append
        queue.writer = lambda *_: (_ for _ in ()).throw(OSError("disk unavailable"))
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.wait_for(lambda: bool(errors))
        with closing(sqlite3.connect(queue.path)) as database:
            payload = database.execute(
                "SELECT payload FROM recording_tasks"
            ).fetchone()[0]
        # A later filter/location change must never retarget the frozen request.
        self.state.IMAGE_FILTERS.storage_path = "another-location"
        entered, release = threading.Event(), threading.Event()

        def successful_retry(request, stage):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("retry was not released")
            export_lens(request, stage)

        queue.writer = successful_retry
        try:
            self.assertEqual(self.storage.retry_failed_recordings(), 1)
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.storage.retry_failed_recordings(), 0)
            with closing(sqlite3.connect(queue.path)) as database:
                self.assertEqual(
                    database.execute("SELECT payload FROM recording_tasks").fetchone()[
                        0
                    ],
                    payload,
                )
            self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 0)
        finally:
            release.set()
        self.wait_for(lambda: queue.pending() == 0)
        self.storage.shutdown_recording()
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)
        self.assertEqual(
            {file.name for file in (self.root / "output").rglob("raw/*")},
            {image.filename for image in self.sample.images.values()},
        )
        self.assertFalse((self.root / "another-location").exists())

    def test_retry_after_queue_close_does_not_touch_database(self):
        queue = RecordingQueue(
            self.root / "closed.sqlite3", lambda _: None, lambda _: None
        )
        queue.close()
        with self.assertRaisesRegex(RuntimeError, "shutting down"):
            queue.retry_failed()

    def test_history_clear_rejects_queued_source_ownership(self):
        from fastapi import HTTPException

        from app.api.endpoints import history

        self.storage.start()
        _, entered, _ = self.blocked_queue()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        with (
            patch.object(history, "_require"),
            patch.object(history, "JOBS", {}),
            patch.object(history, "TASKS", {}),
        ):
            with self.assertRaises(HTTPException) as error:
                asyncio.run(history.clear_history())
        self.assertEqual(error.exception.status_code, 409)
        self.assertTrue(Path(self.sample.images["h"].absolute_path).exists())

    def test_close_waits_for_writer_without_holding_state_lock(self):
        self.storage.start()
        _, entered, release = self.blocked_queue()
        self.storage.enqueue_store(self.manifest, self.sample, self.result)
        self.assertTrue(entered.wait(1))
        closer = threading.Thread(target=self.storage.shutdown_recording)
        closer.start()
        try:
            self.assertTrue(closer.is_alive())
            release.set()
            closer.join(timeout=5)
            self.assertFalse(closer.is_alive())
            self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)
        finally:
            release.set()
            closer.join(timeout=5)

    def test_direct_queue_rejects_admission_after_close(self):
        queue = RecordingQueue(
            self.root / "direct.sqlite3", lambda _: None, lambda _: None
        )
        queue.close()
        with self.assertRaisesRegex(RuntimeError, "shutting down"):
            queue.start()
        self.assertEqual(queue.counts("missing", empty_counts())[0]["lenses"], 0)

    def legacy_database(self, path, *, payload=None):
        counts = empty_counts()
        counts.pop("total_lenses")  # Earliest counters predated this field.
        counts.update(lenses=2, images=8, positions={"1": 2}, errors={"Surface": 2})
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE recording_runs(key TEXT PRIMARY KEY, counts TEXT NOT NULL, sequence INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE recording_tasks(id INTEGER PRIMARY KEY AUTOINCREMENT, run_key TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', error TEXT)"
            )
            if payload is not None:
                db.execute(
                    "INSERT INTO recording_runs VALUES (?,?,?)",
                    ("old-capture:window", json.dumps(counts), 3),
                )
                db.execute(
                    "INSERT INTO recording_tasks VALUES (9,?,?,?,?)",
                    ("old-capture:window", payload, "failed", "original disk error"),
                )

    def test_empty_legacy_database_upgrades_once_and_preserves_backup(self):
        path = self.root / "legacy.sqlite3"
        self.legacy_database(path)
        for _ in range(2):
            queue = RecordingQueue(path, lambda _: None, lambda _: None)
            try:
                self.assertEqual(queue.pending(), 0)
                self.assertEqual(queue.counts("unused", empty_counts())[0]["lenses"], 0)
            finally:
                queue.close()
        backups = list(self.root.glob("legacy.pre-v2-*.sqlite3"))
        self.assertEqual(
            len(backups), 1, "Repeated startup must not re-run the migration"
        )
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(
                {r[1] for r in backup.execute("PRAGMA table_info(recording_runs)")},
                {"key", "counts", "sequence"},
            )
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertTrue(
                {"baseline", "capture_key"}
                <= {r[1] for r in db.execute("PRAGMA table_info(recording_runs)")}
            )
            self.assertTrue(
                {"position", "defect_keys", "images"}
                <= {r[1] for r in db.execute("PRAGMA table_info(recording_tasks)")}
            )

    def test_legacy_pending_frame_recovers_and_sequence_continues_after_upgrade(self):
        path = self.root / "legacy-populated.sqlite3"
        request = RecordingRequest(
            run_key="old-capture:window",
            root=str(self.root / "legacy-output"),
            dataset=self.manifest.name,
            sample=self.sample,
            result=self.result,
            metadata={"storage_information": "Keep original"},
            defect_keys=["Surface"],
            sequence=3,
        )
        payload = request.model_dump_json()
        self.legacy_database(path, payload=payload)
        errors = []
        queue = RecordingQueue(path, lambda _: None, errors.append)
        try:
            saved, reserved = queue.counts(request.run_key, empty_counts())
            self.assertEqual(
                (saved["lenses"], saved["total_lenses"], reserved["lenses"]), (2, 2, 3)
            )
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT id,payload,status,position,defect_keys,images FROM recording_tasks"
                    ).fetchone(),
                    (9, payload, "pending", "1", '["Surface"]', 4),
                )
            queue.enqueue(request, saved)
        finally:
            queue.close()
        self.assertEqual(errors, [])
        self.assertEqual(queue.pending(), 0)
        saved, reserved = queue.counts(request.run_key, empty_counts())
        self.assertEqual(saved, reserved)
        self.assertEqual(
            (saved["lenses"], saved["total_lenses"], saved["images"]), (4, 4, 16)
        )
        files = list((self.root / "legacy-output").rglob("*.json"))
        self.assertEqual(len(files), 8)
        self.assertEqual({p.name.split("_", 1)[0] for p in files}, {"000003", "000004"})
        self.assertTrue(
            all(
                json.loads(p.read_text())["storage_information"] == "Keep original"
                for p in files
            )
        )
        backup_path = next(self.root.glob("legacy-populated.pre-v2-*.sqlite3"))
        with closing(sqlite3.connect(backup_path)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT id,payload,status,error FROM recording_tasks"
                ).fetchone(),
                (9, payload, "failed", "original disk error"),
            )

    def test_invalid_legacy_payload_rolls_back_schema_without_deleting_request(self):
        path = self.root / "legacy-invalid.sqlite3"
        self.legacy_database(path, payload="{invalid-json")
        with self.assertRaises(ValueError):
            RecordingQueue(path, lambda _: None, lambda _: None)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(
                {r[1] for r in db.execute("PRAGMA table_info(recording_runs)")},
                {"key", "counts", "sequence"},
            )
            self.assertEqual(
                db.execute(
                    "SELECT payload,status,error FROM recording_tasks WHERE id=9"
                ).fetchone(),
                ("{invalid-json", "failed", "original disk error"),
            )
        self.assertEqual(
            len(list(self.root.glob("legacy-invalid.pre-v2-*.sqlite3"))), 1
        )

    def test_failed_worker_initialization_does_not_cache_a_broken_singleton(self):
        with patch.object(
            self.storage,
            "_refresh_recording_counts",
            side_effect=OSError("fixture refresh failed"),
        ):
            with self.assertRaisesRegex(OSError, "fixture refresh failed"):
                self.storage.start_recording_worker()
        self.assertIsNone(self.storage._recording_queue)
        queue = self.storage.start_recording_worker()
        self.assertEqual(queue.pending(), 0)


if __name__ == "__main__":
    unittest.main()
