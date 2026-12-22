"""Retention is a non-destructive read-only assessment; all fixtures are temporary."""

import json
import tempfile
import unittest
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import settings
from app.models.auth import UserSession
from app.models.datasets import DatasetManifest
from app.services.retention_preview import preview_retention

NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


class RetentionPreviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="retention-preview-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "catalogs").mkdir()
        (self.root / "results").mkdir()

    def catalog(self, identifier, *, age=60, source_type="upload", name="Inspection"):
        manifest = DatasetManifest(
            id=identifier,
            name=name,
            created_at=NOW - timedelta(days=age),
            source_type=source_type,
            source_path="/external/private/raw-folder",
            sample_count=1,
            image_count=4,
            categories={},
            channels={"h": 1},
        )
        path = self.root / "catalogs" / f"{identifier}.json"
        path.write_text(manifest.model_dump_json())
        return path

    def result(self, identifier, age):
        value = {
            "dataset_id": identifier,
            "sample_id": "sample-1",
            "position": 1,
            "wt_index": 1,
            "category": "fixture",
            "status": "OK",
            "channels": [
                {
                    "channel": "h",
                    "image_path": "/external/raw.tif",
                    "status": "OK",
                    "defects": [],
                    "engine": "fixture",
                    "elapsed_ms": 2,
                }
            ],
            "defects": [],
            "created_at": (NOW - timedelta(days=age)).isoformat(),
        }
        path = self.root / "results" / f"{identifier}.jsonl"
        path.write_text(json.dumps(value) + "\n")
        return path

    def test_old_catalogues_and_results_are_measured_but_never_deleted(self):
        catalog = self.catalog("old", source_type="local-path")
        result = self.result("old", age=45)
        preview = self.root / "previews" / "old" / "preview.png"
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"fixture")
        untouched = {}
        for folder in ("uploads", "Snapshots", "recordings", "config"):
            path = self.root / folder / "keep.bin"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"keep")
            untouched[path] = path.read_bytes()
        before = {path: path.read_bytes() for path in (catalog, result, preview)}
        output = preview_retention(self.root, 30, now=NOW)
        self.assertEqual(output.mode, "preview-only")
        self.assertEqual(output.dataset_count, 1)
        self.assertEqual(output.eligible[0].result_count, 1)
        self.assertEqual(
            output.managed_bytes, sum(len(value) for value in before.values())
        )
        self.assertTrue(output.eligible[0].external_inputs_retained)
        self.assertNotIn("/external/private", output.model_dump_json())
        self.assertTrue(any("not deleted" in warning for warning in output.warnings))
        for path, content in {**before, **untouched}.items():
            self.assertEqual(path.read_bytes(), content)

    def test_recent_inspection_and_setup_datasets_are_protected(self):
        self.catalog("recent-catalog", age=1)
        self.catalog("recent-rerun")
        self.result("recent-rerun", age=1)
        self.catalog("setup", source_type="setup-upload")
        self.catalog("legacy-setup", name="Focus Check · Camera Head 1")
        self.catalog("eligible")
        output = preview_retention(self.root, 30, now=NOW)
        self.assertEqual([item.dataset_id for item in output.eligible], ["eligible"])

    def test_batch_archives_are_counted_and_recent_stopped_runs_protect_catalogues(self):
        from app.models.inspection import JobState
        from app.persistence.inspection_runs import BatchRun, run_result_path, save_run

        old = self.catalog("old")
        self.catalog("recent")
        with patch.object(settings, "storage_root", str(self.root)):
            for dataset, age in (("old", 40), ("recent", 1)):
                job = JobState(
                    id=f"{dataset}-job", dataset_id=dataset, status="cancelled",
                    total=2, completed=1, started_at=NOW - timedelta(days=age),
                    finished_at=NOW - timedelta(days=age),
                )
                save_run(BatchRun(job=job))
                run_result_path(job.id).write_bytes(b"saved archive")
        output = preview_retention(self.root, 30, now=NOW)
        self.assertEqual([item.dataset_id for item in output.eligible], ["old"])
        self.assertEqual(output.managed_bytes, old.stat().st_size + len(b"saved archive"))

    def test_corrupt_or_pending_history_is_excluded_and_reported(self):
        self.catalog("invalid-result")
        (self.root / "results" / "invalid-result.jsonl").write_text("not json\n")
        self.catalog("pending-result")
        (self.root / "results" / "pending-result.jsonl").write_text('{"pending":')
        (self.root / "catalogs" / "invalid-catalog.json").write_text("not json")
        output = preview_retention(self.root, 30, now=NOW)
        self.assertEqual(output.dataset_count, 0)
        self.assertEqual(output.invalid_catalogs, 3)
        self.assertTrue(any("excluded" in warning for warning in output.warnings))

    def test_linked_previews_are_not_traversed_or_counted(self):
        self.catalog("old")
        external = self.root / "external-test-fixture"
        external.mkdir()
        (external / "do-not-follow.bin").write_bytes(b"not counted")
        linked = self.root / "previews" / "old"
        linked.parent.mkdir()
        try:
            linked.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("Directory symlink creation is not permitted")
        output = preview_retention(self.root, 30, now=NOW)
        self.assertEqual(
            output.managed_bytes, (self.root / "catalogs" / "old.json").stat().st_size
        )
        self.assertTrue(any("incomplete" in warning for warning in output.warnings))
        self.assertEqual((external / "do-not-follow.bin").read_bytes(), b"not counted")

    def test_unsafe_catalogue_id_and_invalid_limits_do_not_escape_managed_storage(self):
        self.catalog("valid")
        path = self.root / "catalogs" / "valid.json"
        data = json.loads(path.read_text())
        data["id"] = "../outside"
        path.write_text(json.dumps(data))
        self.assertEqual(preview_retention(self.root, 30, now=NOW).invalid_catalogs, 1)
        for days in (0, 3651):
            with self.assertRaises(ValueError):
                preview_retention(self.root, days, now=NOW)

    def test_http_permissions_setup_validation_and_no_delete_route(self):
        from app.api import routes
        from app.services import system_state as state

        app = FastAPI()
        app.include_router(routes.router)
        with (
            patch.object(settings, "storage_root", str(self.root)),
            patch.object(
                state,
                "REQUEST_SESSION",
                ContextVar("retention-test-user", default=None),
            ),
            patch.object(
                state,
                "SESSION",
                UserSession(username="service", role="Service", logged_in=True),
            ),
            patch.object(state, "MODE", "SETUP"),
            patch(
                "app.services.auth_sessions.session_user",
                side_effect=lambda _token: state.SESSION,
            ),
            TestClient(app) as client,
        ):
            response = client.get("/api/v1/maintenance/retention")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["mode"], "preview-only")
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(
                client.get(
                    "/api/v1/maintenance/retention", params={"older_than_days": 0}
                ).status_code,
                422,
            )
            self.assertEqual(
                client.delete("/api/v1/maintenance/retention").status_code, 405
            )
            state.MODE = "AUTO"
            self.assertEqual(
                client.get("/api/v1/maintenance/retention").status_code, 409
            )
            state.MODE = "SETUP"
            state.SESSION = UserSession(
                username="operator", role="Operator", logged_in=True
            )
            self.assertEqual(
                client.get("/api/v1/maintenance/retention").status_code, 403
            )


if __name__ == "__main__":
    unittest.main()
