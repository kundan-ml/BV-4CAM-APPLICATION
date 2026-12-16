"""Readiness, queue inspection and secret-free support exports without hardware."""

import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Response

from app.models.auth import UserSession
from app.models.storage import ImageFilterSettings, StorageRuntime
from app.models.system import SystemSettings
from app.services import system_state as state
from app.services import workstation_diagnostics as diagnostics


class WorkstationDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory).resolve()
        self.data = self.root / "data"
        self.output = self.root / "output"
        self.data.mkdir()
        self.output.mkdir()
        self.config = SimpleNamespace(
            storage_root=str(self.data),
            storage_min_free_mb=1,
            app_name="PRIVATE CUSTOMER AND SECRET",
            _resolve_path=lambda value: Path(value),
        )
        self.enterContext(patch.object(diagnostics, "settings", self.config))
        self.enterContext(
            patch.object(
                state,
                "SYSTEM_SETTINGS",
                SystemSettings(
                    output_directory=str(self.output),
                    inspection_pipeline=["classification", "detection"],
                    pipeline_execution="filter",
                ),
            )
        )
        self.enterContext(patch.object(state, "IMAGE_FILTERS", ImageFilterSettings()))
        self.enterContext(patch.object(state, "STORAGE_RUNTIME", StorageRuntime()))
        self.enterContext(
            patch.object(
                diagnostics, "config_file", side_effect=lambda name: self.root / name
            )
        )
        self.enterContext(
            patch(
                "app.engines.ml_config.config_file", side_effect=lambda name: self.root / name
            )
        )
        self.enterContext(
            patch.object(
                diagnostics,
                "hardware_summary",
                return_value={
                    "camera_connections": 2,
                    "production_trigger_ready": False,
                    "acquisition_mode": "commissioning",
                },
            )
        )
        self.enterContext(
            patch.dict(
                "sys.modules",
                {
                    "app.services.halcon_adapter": SimpleNamespace(
                        BRIDGE=SimpleNamespace(version="test-native", reason=None)
                    )
                },
            )
        )

    def detector_config(self, **changes):
        weights = self.root / "detector.pt"
        weights.touch()
        config = {
            "model_path": str(weights),
            "device": "cpu",
            "channels": ["n", "h"],
            "class_order": ["pass", "defect"],
            "pass_classes": ["pass"],
            "fail_classes": ["defect"],
            "thresholds": {"pass": 0.5, "defect": 0.5},
        }
        config.update(changes)
        path = self.root / "ml-inspection.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_model_health_checks_configuration_without_loading_weights(self):
        config = self.detector_config()
        original = config.read_bytes()
        with patch.object(diagnostics, "_module_available", return_value=True):
            health = diagnostics.model_diagnostic("detection", True)
        self.assertEqual(health.status, "ready")
        self.assertTrue(health.configuration_valid)
        self.assertTrue(health.model_file_present)
        self.assertEqual(health.channels, ["n", "h"])
        self.assertEqual(len(health.revision), 64)
        self.assertIsNone(health.loaded)
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual((self.root / "detector.pt").stat().st_size, 0)

    def test_external_runtime_is_unverified_not_falsely_ready(self):
        executable = self.root / "python.exe"
        executable.touch()
        self.detector_config(python_executable=str(executable))
        with patch.object(diagnostics, "_module_available") as discovery:
            health = diagnostics.model_diagnostic("detection", True)
        discovery.assert_not_called()
        self.assertEqual(health.status, "unverified")
        self.assertIsNone(health.runtime_available)

    def test_missing_model_packages_and_files_are_explicit_failures(self):
        self.detector_config()
        with patch.object(diagnostics, "_module_available", return_value=False):
            self.assertEqual(
                diagnostics.model_diagnostic("detection", True).status, "unavailable"
            )
        (self.root / "detector.pt").unlink()
        result = diagnostics.model_diagnostic("detection", True)
        self.assertFalse(result.model_file_present)
        self.assertNotIn(str(self.root), result.message)

    def test_invalid_configuration_is_not_replaced_or_echoed(self):
        path = self.root / "ml-inspection.json"
        path.write_text('{"password":"VERY-PRIVATE"}', encoding="utf-8")
        result = diagnostics.model_diagnostic("detection", True)
        self.assertFalse(result.configuration_valid)
        self.assertNotIn("VERY-PRIVATE", result.model_dump_json())
        self.assertEqual(path.read_text(), '{"password":"VERY-PRIVATE"}')
        path.unlink()
        diagnostics.model_diagnostic("detection", True)
        self.assertFalse(path.exists())

    def test_failed_halcon_worker_is_not_reported_ready(self):
        import sys

        bridge = sys.modules["app.services.halcon_adapter"].BRIDGE
        bridge.reason = "Licence has expired at /private/customer/license.dat"
        result = diagnostics.model_diagnostic("rule-based", True)
        self.assertEqual(result.status, "unavailable")
        self.assertNotIn("/private", result.model_dump_json())
        self.assertIsNone(result.loaded)

    def test_status_does_not_create_directories_or_start_recording(self):
        status = diagnostics.snapshot()
        self.assertEqual(status.pipeline.order, ["classification", "detection"])
        self.assertEqual(status.pipeline.execution, "filter")
        self.assertFalse(status.pipeline.ready)
        self.assertFalse((self.output / "Image Storage").exists())
        self.assertFalse((self.data / "recording_queue.sqlite3").exists())
        self.assertFalse((self.root / "classification-inspection.json").exists())
        self.assertEqual(status.recording.pending_lenses, 0)
        self.assertIsInstance(status.inference.lanes["ml"].last_execution_ms, float)

    def test_queue_counts_include_failed_requests_without_resetting_them(self):
        queue = self.data / "recording_queue.sqlite3"
        with closing(sqlite3.connect(queue)) as database:
            database.execute(
                "CREATE TABLE recording_tasks(status TEXT, payload TEXT, error TEXT)"
            )
            database.executemany(
                "INSERT INTO recording_tasks VALUES (?, ?, ?)",
                [
                    ("pending", "secret-image-path", None),
                    ("failed", "secret-payload", "secret-error"),
                ],
            )
            database.commit()
        result = diagnostics.recording_diagnostic()
        self.assertTrue(result.queue_available)
        self.assertEqual((result.pending_lenses, result.failed_lenses), (1, 1))
        self.assertNotIn("secret", result.model_dump_json())
        with closing(sqlite3.connect(queue)) as database:
            self.assertEqual(
                database.execute(
                    "SELECT status FROM recording_tasks ORDER BY rowid"
                ).fetchall(),
                [("pending",), ("failed",)],
            )

    def test_unreadable_queue_is_unknown_not_an_empty_success(self):
        (self.data / "recording_queue.sqlite3").write_bytes(b"corrupt")
        self.assertFalse(diagnostics.recording_diagnostic().queue_available)

    def test_storage_reserve_and_missing_destination_do_not_fallback(self):
        usage = SimpleNamespace(free=10, total=100)
        with patch.object(diagnostics.shutil, "disk_usage", return_value=usage):
            result = diagnostics.storage_diagnostic("output", self.output)
        self.assertEqual(result.status, "error")
        self.assertEqual(result.free_bytes, 10)
        missing = self.output / "disconnected-volume"
        with patch.object(diagnostics.shutil, "disk_usage") as disk:
            result = diagnostics.storage_diagnostic("output", missing, write_test=True)
        disk.assert_not_called()
        self.assertFalse(missing.exists())
        self.assertFalse(result.writable)
        self.assertEqual(result.status, "error")

    def test_explicit_storage_write_test_cleans_up_and_reports_failure(self):
        before = set(self.output.iterdir())
        result = diagnostics.storage_diagnostic("output", self.output, write_test=True)
        self.assertTrue(result.write_tested)
        self.assertTrue(result.writable)
        self.assertEqual(set(self.output.iterdir()), before)
        with patch.object(
            diagnostics.tempfile,
            "TemporaryFile",
            side_effect=PermissionError("secret-path"),
        ):
            result = diagnostics.storage_diagnostic(
                "output", self.output, write_test=True
            )
        self.assertFalse(result.writable)
        self.assertNotIn("secret-path", result.message)

    def test_bundle_is_allowlisted_and_contains_no_paths_private_files_or_device_text(
        self,
    ):
        self.detector_config(device="PRIVATE-CUSTOM-DEVICE")
        for name in (
            "license.dat",
            "config.json",
            "users.sqlite3",
            "backend.log",
            "frame.png",
        ):
            (self.data / name).write_text("SECRET-CREDENTIALS", encoding="utf-8")
        snapshot = diagnostics.snapshot()
        binary = diagnostics.diagnostic_bundle(snapshot)
        with zipfile.ZipFile(io.BytesIO(binary)) as archive:
            self.assertEqual(
                set(archive.namelist()), {"diagnostics.json", "README.txt"}
            )
            text = archive.read("diagnostics.json").decode()
        payload = json.loads(text)
        for secret in (
            str(self.root),
            "PRIVATE CUSTOMER",
            "PRIVATE-CUSTOM-DEVICE",
            "SECRET-CREDENTIALS",
            "license.dat",
            "users.sqlite3",
        ):
            self.assertNotIn(secret, text)
        self.assertNotIn("path", payload["storage"][0])
        self.assertIn("lanes", payload["inference"])


class WorkstationDiagnosticPermissionsTests(unittest.TestCase):
    def test_logged_out_cannot_read_and_operator_cannot_export_or_probe(self):
        from app.api.endpoints import diagnostics as endpoints

        for role, logged_in, operation in [
            ("NoUser", False, lambda: endpoints.workstation_status(Response())),
            ("Operator", True, endpoints.download_diagnostics),
            ("Tester", True, lambda: endpoints.validate_storage(Response())),
        ]:
            token = state.REQUEST_SESSION.set(
                UserSession(username="test", role=role, logged_in=logged_in)
            )
            try:
                with self.assertRaises(HTTPException) as raised:
                    operation()
                self.assertEqual(raised.exception.status_code, 403)
            finally:
                state.REQUEST_SESSION.reset(token)

    def test_storage_probe_requires_setup_mode(self):
        from app.api.endpoints import diagnostics as endpoints

        token = state.REQUEST_SESSION.set(
            UserSession(username="test", role="Administrator", logged_in=True)
        )
        try:
            with patch.object(state, "MODE", "AUTO"):
                with self.assertRaises(HTTPException) as raised:
                    endpoints.validate_storage(Response())
            self.assertEqual(raised.exception.status_code, 409)
        finally:
            state.REQUEST_SESSION.reset(token)


class RecordingRetryEndpointTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.api.endpoints import diagnostics as endpoints

        self.endpoints = endpoints
        self.enterContext(patch.object(state, "MODE", "SETUP"))
        self.enterContext(patch.object(endpoints, "JOBS", {}))
        self.enterContext(patch.object(endpoints, "TASKS", {}))
        self.enterContext(
            patch.object(endpoints, "camera_inspection_active", return_value=False)
        )
        self.enterContext(
            patch.object(
                endpoints.engine_workers, "snapshot", return_value={"active_frames": 0}
            )
        )
        self.token = state.REQUEST_SESSION.set(
            UserSession(username="service", role="Service", logged_in=True)
        )
        self.addCleanup(state.REQUEST_SESSION.reset, self.token)

    async def test_retry_uses_existing_recording_worker_and_returns_counters(self):
        with (
            patch.object(
                self.endpoints, "run_worker", new_callable=AsyncMock, return_value=2
            ) as worker,
            patch.object(
                self.endpoints.diagnostics,
                "recording_diagnostic",
                return_value=SimpleNamespace(pending_lenses=2, failed_lenses=0),
            ),
        ):
            response = Response()
            result = await self.endpoints.retry_recording(response)
        self.assertEqual(
            result.model_dump(),
            {"retried_lenses": 2, "pending_lenses": 2, "failed_lenses": 0},
        )
        self.assertEqual(
            worker.await_args.args[1],
            self.endpoints.storage_service.retry_failed_recordings,
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_active_batch_or_camera_inspection_rejects_retry(self):
        for attribute, value in [
            ("JOBS", {"job": SimpleNamespace(status="running")}),
            ("TASKS", {"task": SimpleNamespace(done=lambda: False)}),
        ]:
            with patch.object(self.endpoints, attribute, value):
                with self.assertRaises(HTTPException) as raised:
                    await self.endpoints.retry_recording(Response())
            self.assertEqual(raised.exception.status_code, 409)
        with patch.object(
            self.endpoints, "camera_inspection_active", return_value=True
        ):
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.retry_recording(Response())
        self.assertEqual(raised.exception.status_code, 409)

    async def test_operator_cannot_retry_and_database_errors_are_sanitized(self):
        token = state.REQUEST_SESSION.set(
            UserSession(username="operator", role="Operator", logged_in=True)
        )
        try:
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.retry_recording(Response())
            self.assertEqual(raised.exception.status_code, 403)
        finally:
            state.REQUEST_SESSION.reset(token)
        with patch.object(
            self.endpoints,
            "run_worker",
            new_callable=AsyncMock,
            side_effect=sqlite3.OperationalError("PRIVATE DATABASE PATH"),
        ):
            with self.assertRaises(HTTPException) as raised:
                await self.endpoints.retry_recording(Response())
        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("PRIVATE", raised.exception.detail)
