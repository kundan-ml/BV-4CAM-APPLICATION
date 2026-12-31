"""Architecture regressions with temporary files and fake engines only."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.core.config import settings
from app.core.workers import WorkLane, run_worker, shutdown_workers
from app.engines.registry import EngineRegistry
from app.engines.yolov8 import YoloV8Engine
from app.persistence.database import connect_database, enable_concurrent_reads
from app.persistence.files import replace_bytes
from app.persistence.migrations import migrate_accounts
from app.persistence.results import read_results, result_path


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await asyncio.to_thread(shutdown_workers)

    async def test_cancelled_maintenance_still_terminates_if_its_worker_fails(self):
        entered, release = threading.Event(), threading.Event()

        def failing_tick():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test tick was not released")
            raise OSError("test storage failure during shutdown")

        task = asyncio.create_task(run_worker(WorkLane.MAINTENANCE, failing_tick))
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            task.cancel()
            await asyncio.sleep(0.01)
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_job_shutdown_drains_an_active_recording_write(self):
        from app.services import jobs

        entered, release, finished = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )

        def write():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test writer was not released")
            finished.set()

        task = asyncio.create_task(run_worker(WorkLane.RECORDING, write))
        record = SimpleNamespace(status="running")
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            with (
                patch.object(jobs, "TASKS", {"test": task}),
                patch.object(jobs, "JOBS", {"test": record}),
            ):
                draining = asyncio.create_task(jobs.stop_jobs())
                await asyncio.sleep(0.02)
                self.assertFalse(draining.done())
                release.set()
                await draining
            self.assertTrue(finished.is_set())
            self.assertEqual(record.status, "cancelled")
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_recording_can_run_while_inference_lane_is_busy(self):
        entered, release = threading.Event(), threading.Event()

        def native():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test native worker was not released")
            return threading.current_thread().name

        task = asyncio.create_task(run_worker(WorkLane.INFERENCE, native))
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            name = await asyncio.wait_for(
                run_worker(WorkLane.RECORDING, lambda: threading.current_thread().name),
                2,
            )
            self.assertIn("bv4cam-recording", name)
            self.assertFalse(task.done())
        finally:
            release.set()
            self.assertIn("bv4cam-inference", await task)

    async def test_backpressure_bounds_executor_submissions(self):
        release = threading.Event()
        loop = asyncio.get_running_loop()
        tasks = []

        def work():
            if not release.wait(5):
                raise TimeoutError("test IO was not released")

        with patch.object(
            loop, "run_in_executor", wraps=loop.run_in_executor
        ) as submit:
            try:
                tasks = [
                    asyncio.create_task(run_worker(WorkLane.IO, work))
                    for _ in range(12)
                ]
                for _ in range(1000):
                    if submit.call_count >= 4:
                        break
                    await asyncio.sleep(0.001)
                await asyncio.sleep(0.02)
                self.assertEqual(submit.call_count, 4)
            finally:
                release.set()
                await asyncio.gather(*tasks)
            self.assertEqual(submit.call_count, 12)

    async def test_cancellation_waits_for_accepted_writer_and_preserves_context(self):
        entered, release, finished = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        context = ContextVar("inspection-id", default="unset")
        context.set("lens-17")
        values = []

        def write():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test writer was not released")
            values.append(context.get())
            finished.set()

        task = asyncio.create_task(run_worker(WorkLane.RECORDING, write))
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(entered.is_set())
            task.cancel()
            await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(values, ["lens-17"])


class PersistenceTests(unittest.TestCase):
    def test_atomic_replace_failure_preserves_previous_config(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_bytes(b'{"previous": true}')
            with patch(
                "app.persistence.files.os.replace",
                side_effect=PermissionError("test readonly target"),
            ):
                with self.assertRaises(PermissionError):
                    replace_bytes(path, b'{"new": true}')
            self.assertEqual(path.read_bytes(), b'{"previous": true}')
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_sqlite_wal_migration_and_index_keep_existing_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "application.sqlite3"
            with connect_database(path) as connection:
                enable_concurrent_reads(connection)
                migrate_accounts(connection)
                connection.execute(
                    "INSERT INTO users VALUES ('Operator','untouched-hash','Operator',1,'original-date')"
                )
            with connect_database(path) as connection:
                migrate_accounts(connection)
                self.assertEqual(
                    connection.execute("PRAGMA journal_mode").fetchone()[0], "wal"
                )
                self.assertEqual(
                    connection.execute("PRAGMA foreign_keys").fetchone()[0], 1
                )
                self.assertEqual(
                    tuple(connection.execute("SELECT * FROM users").fetchone()),
                    ("Operator", "untouched-hash", "Operator", 1, "original-date"),
                )
                plan = connection.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM users WHERE username=? COLLATE NOCASE",
                    ("operator",),
                ).fetchall()
                self.assertTrue(any("users_lookup_nocase" in row[3] for row in plan))
                self.assertEqual(
                    connection.execute(
                        "SELECT count(*) FROM schema_migrations"
                    ).fetchone()[0],
                    1,
                )

    def test_result_tail_preserves_jsonl_and_zero_limit_contract(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(settings, "storage_root", directory),
        ):
            path = result_path("tray-one")
            path.write_text(
                "\n".join(json.dumps({"i": i}) for i in range(100)) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                read_results("tray-one", 3), [{"i": i} for i in range(97, 100)]
            )
            self.assertEqual(len(read_results("tray-one", 0)), 100)
            self.assertEqual(read_results("missing"), [])


class EngineTests(unittest.TestCase):
    def test_registry_is_lazy_and_does_not_substitute_for_missing_engines(self):
        registry = EngineRegistry()
        created = []

        def factory():
            created.append(True)
            return YoloV8Engine()

        registry.register("future-ml", factory)
        self.assertFalse(created)
        self.assertIs(registry.get("future-ml"), registry.get("future-ml"))
        self.assertEqual(created, [True])
        with self.assertRaises(ValueError):
            registry.register("future-ml", factory)
        with self.assertRaises(ValueError):
            registry.get("unknown")
        with self.assertRaisesRegex(ValueError, "illumination missing"):
            registry.get("future-ml").inspect_lens({})

    def test_legacy_model_imports_refer_to_capability_models(self):
        from app.models import schemas
        from app.models.focus import FocusConfig
        from app.models.inspection import SampleInspection

        self.assertIs(schemas.SampleInspection, SampleInspection)
        self.assertIs(schemas.FocusConfig, FocusConfig)


class ApiContractTests(unittest.TestCase):
    def test_openapi_is_identical_to_pre_refactor_contract(self):
        backend = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            environment = dict(os.environ)
            for key in list(environment):
                if (
                    key.upper().startswith(("LENS_", "HALCON"))
                    or key.upper() == "DSM_ALGO_DIR"
                ):
                    environment.pop(key)
            environment["LENS_DATA_DIR"] = directory
            # Strip only the explicitly added APIs and fields.
            # All pre-existing routes and contracts must keep the original hash.
            script = """
import hashlib,json
from app.main import app
s=app.openapi()
# Optional frame fields are a backward-compatible extension: old four-file
# requests retain the same names and binary format.
frame=s['components']['schemas']['Body_inspect_frame_api_v1_inspect_frame_post']
frame['required']=['bright_field','dark_field','spot','phase_contrast']
for value in frame['properties'].values():
    value.pop('anyOf')
    value.update(type='string',format='binary')
operation=s['paths']['/api/v1/inspect/frame']['post']
operation['requestBody']['required']=True
operation['description']='Inspect one synchronized four-camera frame set.\\n\\nThis is the camera integration boundary: one request equals one lens and\\none HALCON execution. Folder jobs call the same bridge sequentially for\\neach logical lens rather than passing a directory to HALCON.'
hardware_schemas={name for name in s['components']['schemas'] if name in ('CameraAssignment','PeripheralAssignment','HardwareConfig','CameraParameters','CaptureRequest','CameraInspectionRequest','HeadInspectionRequest')}
for path in list(s['paths']):
    if path.startswith(('/api/v1/hardware','/api/v1/diagnostics','/api/v1/config/inspection-recipes','/api/v1/inspection-history','/api/v1/maintenance/')) or path in ('/api/v1/auth/password','/api/v1/auth/activity','/api/v1/system/provenance'):
        s['paths'].pop(path)
for path in ('/api/v1/inspection-runs/{dataset_id}', '/api/v1/inspection-runs/{dataset_id}/{job_id}/results'):
    s['paths'].pop(path)
for path in ('/registration/calibrate','/registration/source-folder','/registration/calibrate-live/{head}','/registration/verify-live/{head}','/registration/aligned/{head}/{channel}.png','/registration/live-preview/{head}/{camera_id}.png'):
    s['paths'].pop('/api/v1'+path)
for name in ('CalibrationChannel','CalibrationRequest','CameraCalibration','LiveRegistrationVerification','VerificationMeasurement'):
    s['components']['schemas'].pop(name)
run=s['paths']['/api/v1/inspect/{dataset_id}/run']['post']
run['parameters']=[parameter for parameter in run['parameters'] if parameter['name'] != 'resume']
for path in ('from-path','upload-folder','upload-zip'):
    operation=s['paths'][f'/api/v1/datasets/{path}']['post']
    operation['parameters']=[parameter for parameter in operation['parameters'] if parameter['name'] != 'include_samples']
    if not operation['parameters']:
        operation.pop('parameters')
for name in hardware_schemas:
    s['components']['schemas'].pop(name)
for name in ('ChangePasswordRequest','ApplicationDiagnostic','ModelDiagnostic','PipelineDiagnostic','WorkerLaneDiagnostic','InferenceDiagnostic','RecordingDiagnostic','StorageDiagnostic','HardwareDiagnostic','WorkstationDiagnostic','StorageValidation','RecordingRetry','InspectionRecipe','RecipeDeletion','RecipeExport-Input','RecipeExport-Output','RecipeInput-Input','RecipeInput-Output','RecipeCamera','RecipeConfiguration-Input','RecipeConfiguration-Output','RecipeModel','JsonValue','RecipeList','RecipePipeline','HistoryItem','HistoryPage','HistorySummary','MetadataBackupPreview','Body_validate_metadata_backup_api_v1_maintenance_backup_validate_post','RetentionDataset','RetentionPreview'):
    s['components']['schemas'].pop(name)
for field in ('inspection_model_type','ml_model_type','output_directory','inspection_pipeline','pipeline_execution','defect_overlay_overlap','detection_profile'):
    s['components']['schemas']['SystemSettings']['properties'].pop(field)
for field in ('source_engine','class_outcome','applied_threshold','overlay_channels'):
    s['components']['schemas']['DefectPrediction']['properties'].pop(field)
s['components']['schemas']['CameraSlot']['properties'].pop('reverse_x')
s['paths'].pop('/api/v1/config/ml-models/{model_type}')
for path in ('/api/v1/auth/desktop-exit-ticket','/api/v1/auth/desktop-exit/validate','/api/v1/system/output-location','/api/v1/actions/lens-snapshot','/api/v1/setup/focus/import-snapshot','/api/v1/setup/focus/cameras','/api/v1/setup/focus/live/{head}'):
    s['paths'].pop(path)
for name in ('ClassificationClass','ClassificationConfig','MLConfig','ModelConfiguration-Input','ModelConfiguration-Output','LensSnapshotRequest','Body_import_lens_snapshot_api_v1_setup_focus_import_snapshot_post','LiveFocusRequest'):
    s['components']['schemas'].pop(name)
print(hashlib.sha256(json.dumps(s,sort_keys=True,separators=(',',':')).encode()).hexdigest())
"""
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=backend,
                env=environment,
                text=True,
                capture_output=True,
                check=True,
            )
        self.assertEqual(
            result.stdout.strip(),
            "81e46085d4b806d9f90e466ecd13b7216bc4179094436e061d8846b0b279a3d1",
        )
