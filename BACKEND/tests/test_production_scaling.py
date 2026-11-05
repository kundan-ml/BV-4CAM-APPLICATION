"""Production hot-path regressions; only temporary data and fake engines."""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.core.upload_workers import active_upload_operations, run_upload
from app.models.datasets import DatasetManifest, FilenameMetadata, SampleRecord
from app.models.inspection import JobState, SampleInspection
from app.persistence.job_archive import archived_baseline, cancel_archived_job
from app.persistence.manifest_cache import ManifestCache
from app.persistence.results import append_result, read_results, result_path, tail_lines
from app.services.catalog import save_manifest
from app.services.dataset_uploads import import_folder, import_zip
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient


def manifest(dataset_id: str = "catalog") -> DatasetManifest:
    return DatasetManifest(
        id=dataset_id,
        name="Test inspection",
        source_type="upload",
        source_path="test-only",
        created_at=datetime.now(timezone.utc),
        sample_count=2,
        image_count=0,
        categories={"test": 2},
        channels={},
        samples=[
            SampleRecord(
                id=f"sample-{index}",
                position=index,
                category="test",
                base_name=f"frame-{index}",
                metadata=FilenameMetadata(),
                images={},
            )
            for index in (1, 2)
        ],
    )


class ResultTailTests(unittest.TestCase):
    def test_readers_wait_for_a_complete_append(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(settings, "storage_root", temporary),
        ):
            entered, release = threading.Event(), threading.Event()
            path = result_path("concurrent")

            class Result:
                def model_dump_json(self):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test writer was not released")
                    return '{"sample_id":"complete"}'

            with ThreadPoolExecutor(max_workers=2) as pool:
                writer = pool.submit(append_result, path, Result())
                try:
                    self.assertTrue(entered.wait(2))
                    reader = pool.submit(read_results, "concurrent", 1)
                    self.assertFalse(reader.done())
                finally:
                    release.set()
                    writer.result(timeout=2)
                self.assertEqual(reader.result(timeout=2), [{"sample_id": "complete"}])

    def test_matches_forward_reader_for_unicode_crlf_blanks_and_long_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "tail.jsonl"
            for separator in ("\n", "\r\n"):
                for terminated in (True, False):
                    rows = [
                        json.dumps({"text": "µ😀\u2028" * 120}, ensure_ascii=False),
                        "",
                        '{"n":2}',
                    ]
                    content = separator.join(rows) + (separator if terminated else "")
                    path.write_bytes(content.encode())
                    with path.open(encoding="utf-8") as source:
                        expected = list(source)
                    for limit in (1, 2, 3, 4, 100):
                        for block_size in (1, 7, 64, 1024):
                            actual = tail_lines(path, limit, block_size=block_size)
                            self.assertEqual(
                                [json.loads(row) for row in actual if row.strip()],
                                [
                                    json.loads(row)
                                    for row in expected[-limit:]
                                    if row.strip()
                                ],
                            )
            path.write_bytes(b"")
            self.assertEqual(tail_lines(path, 4), [])

    def test_positive_limit_never_reads_large_file_prefix(self):
        data = b'{"n":1}\n' * 100000

        class ObservedFile(io.BytesIO):
            bytes_read = 0

            def read(self, size=-1):
                chunk = super().read(size)
                self.bytes_read += len(chunk)
                return chunk

        source = ObservedFile(data)
        with patch.object(Path, "open", return_value=source):
            self.assertEqual(len(tail_lines(Path("fake"), 10)), 10)
        self.assertLessEqual(source.bytes_read, 65536)

    def test_existing_limit_semantics_and_invalid_values(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(settings, "storage_root", temporary),
        ):
            result_path("tray").write_text(
                "\n".join(json.dumps({"i": index}) for index in range(10))
            )
            self.assertEqual(read_results("tray", 2), [{"i": 8}, {"i": 9}])
            self.assertEqual(len(read_results("tray", 0)), 10)
            self.assertEqual(read_results("tray", -8), [{"i": 8}, {"i": 9}])
            with self.assertRaises(ValueError):
                tail_lines(result_path("tray"), 0)


class CatalogCacheTests(unittest.TestCase):
    def test_models_and_summaries_never_expose_cached_mutable_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "manifest.json"
            path.write_text(manifest().model_dump_json())
            cache = ManifestCache()
            first = cache.load(path)
            first.samples[0].metadata.code = "mutated"
            first.samples.clear()
            summary = cache.summary(path)
            summary["categories"]["test"] = 999
            self.assertEqual(len(cache.load(path).samples), 2)
            self.assertIsNone(cache.load(path).samples[0].metadata.code)
            self.assertEqual(cache.summary(path)["categories"]["test"], 2)
            self.assertNotIn("samples", cache.summary(path))

    def test_fingerprint_replacement_delete_and_storage_root_isolation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "a.json"
            second = root / "b.json"
            first.write_text(manifest().model_dump_json())
            changed = manifest().model_copy(update={"name": "Other catalog"})
            second.write_text(changed.model_dump_json())
            cache = ManifestCache()
            self.assertEqual(cache.load(first).name, "Test inspection")
            self.assertEqual(cache.load(second).name, "Other catalog")
            second.replace(first)
            self.assertEqual(cache.load(first).name, "Other catalog")
            first.unlink()
            with self.assertRaises(FileNotFoundError):
                cache.load(first)

    def test_hits_avoid_disk_reads_and_both_budgets_are_enforced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            paths = [root / f"{index}.json" for index in range(4)]
            for path in paths:
                path.write_text(manifest(path.stem).model_dump_json())
            size = paths[0].stat().st_size
            cache = ManifestCache(max_entries=2, max_bytes=size * 3)
            for path in paths:
                cache.load(path)
            self.assertEqual(len(cache._entries), 2)
            with patch.object(
                Path, "read_bytes", side_effect=AssertionError("cache miss")
            ):
                cache.load(paths[-1])
                cache.summary(paths[-1])
            tiny = ManifestCache(max_bytes=1)
            tiny.load(paths[0])
            self.assertEqual(len(tiny._entries), 0)
            limited = ManifestCache(max_entries=10, max_bytes=size * 2)
            for path in paths:
                limited.load(path)
            self.assertLessEqual(limited._bytes, size * 2)

    def test_summary_cache_survives_full_model_eviction_and_has_separate_limits(self):
        with tempfile.TemporaryDirectory() as temporary:
            paths = [Path(temporary) / f"{index}.json" for index in range(20)]
            cache = ManifestCache(max_entries=1, max_summary_entries=20)
            for path in paths:
                path.write_text(manifest(path.stem).model_dump_json())
                cache.summary(path)
            self.assertEqual(len(cache._entries), 1)
            with patch.object(
                Path, "read_bytes", side_effect=AssertionError("summary churn")
            ):
                for path in paths:
                    self.assertEqual(cache.summary(path)["id"], path.stem)
            limited = ManifestCache(max_summary_entries=2)
            for path in paths:
                limited.summary(path)
            self.assertEqual(len(limited._summaries), 2)
            tiny = ManifestCache(max_summary_bytes=1)
            tiny.summary(paths[0])
            self.assertEqual(len(tiny._summaries), 0)


class UploadScalingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.stack.enter_context(patch.object(settings, "storage_root", temporary))
        self.stack.enter_context(
            patch(
                "app.services.tray_layout.get_tray_layout",
                return_value={"images_per_tray": 16},
            )
        )

    async def asyncTearDown(self):
        self.stack.close()

    async def test_folder_copy_and_scan_run_off_event_loop(self):
        from app.api.endpoints import datasets

        entered, release = threading.Event(), threading.Event()
        loop_thread = threading.get_ident()
        worker_threads = []

        def scan(*args, **kwargs):
            worker_threads.append(threading.get_ident())
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test worker was not released")
            return manifest()

        upload = UploadFile(filename="image.h.bmp", file=io.BytesIO(b"abc"))
        with (
            patch("app.services.dataset_uploads.scan_dataset", side_effect=scan),
            patch.object(datasets.state, "add_log"),
        ):
            task = asyncio.create_task(
                datasets.upload_folder([upload], ["image.h.bmp"], "test", "inspection")
            )
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.assertFalse(task.done())
                self.assertGreater(active_upload_operations(), 0)
                # The event loop remains usable while the filesystem is blocked.
                self.assertEqual(
                    await asyncio.wait_for(asyncio.sleep(0, result=42), 1), 42
                )
                self.assertNotEqual(worker_threads, [loop_thread])
            finally:
                release.set()
                await task
        self.assertEqual(active_upload_operations(), 0)

    async def test_cancelled_upload_retains_ownership_until_worker_drains(self):
        from app.api.endpoints.history import _clear_history

        entered, release = threading.Event(), threading.Event()

        def blocked():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test worker was not released")

        task = asyncio.create_task(run_upload(blocked))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            self.assertGreater(active_upload_operations(), 0)
            with self.assertRaises(HTTPException) as denied:
                _clear_history()
            self.assertEqual(denied.exception.status_code, 409)
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(active_upload_operations(), 0)

    async def test_folder_path_limits_and_failure_cleanup(self):
        for index, relative in enumerate(
            ("../outside.bmp", "C:\\outside.bmp", "/outside.bmp", "a/../outside.bmp")
        ):
            stage = self.root / f"stage{index}"
            with self.assertRaises(HTTPException):
                import_folder(
                    [(io.BytesIO(b"abc"), relative)],
                    stage,
                    lambda path: path,
                    "test",
                    "inspection",
                )
            self.assertFalse(stage.exists())
        stage = self.root / "duplicate"
        with self.assertRaises(HTTPException):
            import_folder(
                [(io.BytesIO(b"abc"), "a.bmp"), (io.BytesIO(b"abc"), "A.bmp")],
                stage,
                lambda path: path,
                "test",
                "inspection",
            )
        self.assertFalse(stage.exists())
        with patch.object(settings, "max_upload_mb", 0):
            with self.assertRaises(HTTPException) as oversized:
                import_folder(
                    [(io.BytesIO(b"abc"), "a.bmp")],
                    stage,
                    lambda path: path,
                    "test",
                    "inspection",
                )
        self.assertEqual(oversized.exception.status_code, 413)
        self.assertFalse(stage.exists())

    async def test_zip_limits_traversal_and_valid_import(self):
        def archive(entries):
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as output:
                for name, content in entries:
                    output.writestr(name, content)
            data.seek(0)
            return data

        stage = self.root / "zip-stage"
        with self.assertRaises(HTTPException) as unsafe:
            import_zip(
                archive([("../outside.bmp", b"abc")]), stage, lambda path: path, "test"
            )
        self.assertEqual(unsafe.exception.status_code, 400)
        self.assertFalse(stage.exists())
        self.assertFalse(stage.with_suffix(".zip").exists())
        with patch.object(settings, "max_upload_mb", 1):
            with self.assertRaises(HTTPException) as expanded:
                import_zip(
                    archive([("image.h.bmp", b"x" * (1024 * 1024 + 1))]),
                    stage,
                    lambda path: path,
                    "test",
                )
        self.assertEqual(expanded.exception.status_code, 413)
        result = import_zip(
            archive([("lens.h.bmp", b"original")]), stage, lambda path: path, "test"
        )
        self.assertEqual(result.image_count, 1)
        self.assertEqual((stage / "lens.h.bmp").read_bytes(), b"original")
        self.assertFalse(stage.with_suffix(".zip").exists())


class JobRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temporary)
        self.stack.enter_context(patch.object(settings, "storage_root", temporary))
        self.stack.enter_context(
            patch.object(settings, "completed_job_cache_entries", 2)
        )
        self.stack.enter_context(patch.object(settings, "completed_job_cache_rows", 4))
        self.stack.enter_context(
            patch.object(settings, "max_active_inspection_jobs", 2)
        )
        from app.services import jobs

        self.jobs = jobs
        from app.models.auth import UserSession
        from app.services import system_state

        self.stack.enter_context(
            patch.object(
                system_state,
                "SESSION",
                UserSession(
                    username="retention-fixture", role="Operator", logged_in=True
                ),
            )
        )
        for attribute in (
            "JOBS",
            "JOB_RESULTS",
            "TASKS",
            "SUBSCRIBERS",
            "_INSPECTION_DATASETS",
        ):
            self.stack.enter_context(patch.object(jobs, attribute, {}))
        self.stack.enter_context(patch.object(jobs, "LIVE_SUBSCRIBERS", set()))
        self.stack.enter_context(patch.object(jobs, "_CACHE_ERROR", None))
        from app.api.endpoints import inspection

        self.stack.enter_context(patch.object(inspection, "JOBS", jobs.JOBS))
        self.stack.enter_context(patch.object(inspection, "TASKS", jobs.TASKS))
        save_manifest(manifest())

    async def asyncTearDown(self):
        self.stack.close()

    def add_job(
        self,
        identifier: str,
        dataset_id: str = "catalog",
        status: str = "completed",
        rows: int = 2,
    ):
        record = JobState(
            id=identifier,
            dataset_id=dataset_id,
            status=status,
            total=rows,
            completed=rows,
            started_at=datetime.now(timezone.utc),
        )
        self.jobs.JOBS[identifier] = record
        self.jobs.JOB_RESULTS[identifier] = [
            {"sample_id": f"sample-{index}", "status": "OK", "job": identifier}
            for index in range(rows)
        ]
        return record

    async def test_setup_visibility_cache_is_bounded_without_creating_jobs(self):
        setup = manifest().model_copy(update={"source_type": "setup-upload"})
        path = self.root / "catalogs" / "catalog.json"
        with (
            patch.object(self.jobs, "manifest_path", return_value=path),
            patch.object(self.jobs, "load_manifest", return_value=setup),
        ):
            for index in range(300):
                job = JobState(
                    id=str(index),
                    dataset_id=f"setup-{index}",
                    status="completed",
                    total=1,
                    completed=1,
                    started_at=datetime.now(timezone.utc),
                )
                self.assertFalse(self.jobs._is_visible_job(job))
        self.assertLessEqual(len(self.jobs._INSPECTION_DATASETS), 256)
        self.assertEqual(self.jobs.JOBS, {})

    async def test_retire_many_jobs_preserves_live_snapshot_and_archived_api(self):
        for index in range(20):
            self.add_job(str(index))
            before = self.jobs.live_snapshot()
            await self.jobs.compact_completed_jobs()
            self.assertEqual(before, self.jobs.live_snapshot())
            self.assertLessEqual(len(self.jobs.JOBS), 2)
            self.assertLessEqual(sum(map(len, self.jobs.JOB_RESULTS.values())), 4)
        self.assertNotIn("0", self.jobs.JOBS)
        self.assertEqual(self.jobs.get_job("0").status, "completed")
        self.assertEqual(self.jobs.get_job("19").id, "19")
        self.assertIsNone(self.jobs.get_job("unknown"))
        from app.api.endpoints.inspection import router

        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            self.assertEqual(client.get("/jobs/0").json()["id"], "0")
            self.assertEqual(client.get("/jobs/unknown").status_code, 404)

    async def test_row_budget_pins_latest_snapshot_and_never_evicts_active_or_subscribed(
        self,
    ):
        active = self.add_job("active", status="running", rows=3)
        subscribed = self.add_job("subscribed", rows=1)
        self.jobs.SUBSCRIBERS[subscribed.id] = {asyncio.Queue()}
        self.add_job("retire", rows=1)
        latest = self.add_job("latest", rows=10)
        await self.jobs.compact_completed_jobs()
        self.assertNotIn("retire", self.jobs.JOBS)
        self.assertIn(active.id, self.jobs.JOBS)
        self.assertIn(subscribed.id, self.jobs.JOBS)
        self.assertIn(latest.id, self.jobs.JOBS)
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], active.id)
        self.assertEqual(len(self.jobs.JOB_RESULTS[latest.id]), 10)

    async def test_archive_failure_keeps_results_and_backpressures_until_recovery(self):
        for identifier in ("old", "middle", "latest"):
            self.add_job(identifier)
        with (
            patch.object(self.jobs, "archive_jobs", side_effect=OSError("full disk")),
            self.assertLogs(self.jobs.__name__, level="ERROR"),
        ):
            await self.jobs.compact_completed_jobs()
        self.assertIn("old", self.jobs.JOB_RESULTS)
        with self.assertRaises(HTTPException) as rejected:
            self.jobs.check_job_admission()
        self.assertEqual(rejected.exception.status_code, 503)
        await self.jobs.compact_completed_jobs()
        self.jobs.check_job_admission()
        self.assertIsNone(self.jobs.job_cache_status()["archive_error"])

    async def test_slow_archive_does_not_hold_frame_lock_and_blocks_history_clear(self):
        from app.api.endpoints.history import _clear_history
        from app.core.data_operations import active_data_operations
        from app.services.frame_inspection import frame_transaction

        for identifier in ("old", "middle", "latest"):
            self.add_job(identifier)
        entered, release = threading.Event(), threading.Event()
        original = self.jobs.archive_jobs

        def blocked(records):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test archive not released")
            original(records)

        with patch.object(self.jobs, "archive_jobs", side_effect=blocked):
            task = asyncio.create_task(self.jobs.compact_completed_jobs())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.assertGreater(active_data_operations(), 0)

                async def next_frame():
                    async with frame_transaction():
                        return "admitted"

                self.assertEqual(await asyncio.wait_for(next_frame(), 1), "admitted")
                with self.assertRaises(HTTPException) as rejected:
                    _clear_history()
                self.assertEqual(rejected.exception.status_code, 409)
            finally:
                release.set()
                await task
        self.assertEqual(active_data_operations(), 0)

    async def test_active_job_limit_and_same_dataset_idempotence(self):
        self.add_job("active-one", status="running")
        self.add_job("active-two", status="queued")
        with self.assertRaises(HTTPException) as rejected:
            self.jobs.check_job_admission()
        self.assertEqual(rejected.exception.status_code, 429)
        from app.api.endpoints.inspection import inspect_run
        from app.models.inspection import RunInspectionRequest

        self.assertEqual(
            (await inspect_run("catalog", RunInspectionRequest())).id, "active-two"
        )

    async def test_archived_manual_baseline_restores_all_lenses_without_rewriting_jsonl(
        self,
    ):
        self.add_job("manual-old", rows=1)
        save_manifest(manifest("other"))
        self.add_job("other-one", dataset_id="other")
        self.add_job("other-two", dataset_id="other")
        await self.jobs.compact_completed_jobs()
        self.assertNotIn("manual-old", self.jobs.JOBS)
        self.assertEqual(archived_baseline("catalog")[0]["sample_id"], "sample-0")
        sample = SampleInspection(
            dataset_id="catalog",
            sample_id="sample-1",
            position=1,
            wt_index=1,
            category="test",
            status="OK",
            channels=[],
            defects=[],
            created_at=datetime.now(timezone.utc),
        )
        self.jobs.publish_single_inspection(manifest(), sample)
        self.assertEqual(
            [row["sample_id"] for row in self.jobs.live_snapshot()["results"]],
            ["sample-0", "sample-1"],
        )
        self.assertFalse(result_path("catalog").exists())

    async def test_archived_cancel_changes_only_metadata_and_history_clear_removes_archive(
        self,
    ):
        from app.api.endpoints.history import _clear_history
        from app.services import system_state

        self.add_job("old")
        self.add_job("middle")
        self.add_job("latest")
        await self.jobs.compact_completed_jobs()
        before = archived_baseline("catalog")
        self.assertEqual(cancel_archived_job("old").status, "cancelled")
        self.assertEqual(archived_baseline("catalog"), before)
        with patch.object(system_state, "add_log"):
            _clear_history()
        self.assertIsNone(self.jobs.get_job("old"))
        self.assertEqual(self.jobs.JOBS, {})
        self.assertEqual(self.jobs.JOB_RESULTS, {})
        self.assertFalse((self.root / "results" / "job_archive.sqlite3").exists())


class StatisticsScalingTests(unittest.TestCase):
    def test_deduplication_window_and_compact_json_survive_reload(self):
        from app.services import statistics_service as statistics

        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            stack.enter_context(patch.object(settings, "storage_root", temporary))
            stack.enter_context(patch.object(statistics, "_loaded_root", None))
            stack.enter_context(patch.object(statistics, "_statistics", {}))
            stack.enter_context(patch.object(statistics, "_seen_ids", set()))
            path = Path(temporary) / "statistics_runtime.json"
            path.write_text(
                json.dumps(
                    {
                        "total": 4096,
                        "OK": 4096,
                        "NOK": 0,
                        "WARN": 0,
                        "defects": {},
                        "last_export": None,
                        "seen": [f"old-{index}" for index in range(4096)],
                    }
                )
            )
            result = SampleInspection(
                dataset_id="dataset",
                sample_id="sample",
                position=1,
                wt_index=1,
                category="test",
                status="OK",
                channels=[],
                defects=[],
                created_at=datetime.now(timezone.utc),
            )
            statistics.record(result)
            statistics.record(result)
            self.assertEqual(statistics.snapshot()["total"], 4097)
            saved = json.loads(path.read_text())
            self.assertEqual(len(saved["seen"]), 4096)
            self.assertNotIn("old-0", statistics._seen_ids)
            self.assertNotIn("\n", path.read_text())
            statistics._loaded_root = None
            statistics.record(result)
            self.assertEqual(statistics.snapshot()["total"], 4097)
