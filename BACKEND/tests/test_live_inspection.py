"""Shared-viewer regression checks. All files/jobs live in temporary storage."""

from __future__ import annotations

import asyncio
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.models.schemas import (
    ChannelInspection,
    DatasetManifest,
    FilenameMetadata,
    ImageRecord,
    RunInspectionRequest,
    SampleInspection,
    SampleRecord,
    UserSession,
)
from app.services.catalog import save_manifest


class LiveInspectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="shared-inspection-tests-")
        self.override = patch.object(settings, "storage_root", self.temporary.name)
        self.override.start()
        # Import services only after selecting isolated storage. Never touch the
        # developer's history, start HALCON, or create production inspections.
        from app.services import jobs

        self.jobs = jobs
        from app.services import auth_sessions, system_state

        self.session_patch = patch.object(
            system_state,
            "SESSION",
            UserSession(username="fixture", role="Operator", logged_in=True),
        )
        self.session_patch.start()
        # These tests exercise publication, not credential verification. Explicit
        # request identities replace the old implicit shared-station login.
        self.identity_patch = patch.object(
            auth_sessions,
            "session_user",
            side_effect=lambda _token: system_state.SESSION,
        )
        self.identity_patch.start()
        self.original_jobs = dict(jobs.JOBS)
        self.original_results = dict(jobs.JOB_RESULTS)
        self.original_subscribers = set(jobs.LIVE_SUBSCRIBERS)
        jobs.JOBS.clear()
        jobs.JOB_RESULTS.clear()
        jobs.LIVE_SUBSCRIBERS.clear()
        self.manifest = self.make_manifest("dataset-a")

    async def asyncTearDown(self) -> None:
        self.identity_patch.stop()
        self.session_patch.stop()
        self.jobs.JOBS.clear()
        self.jobs.JOBS.update(self.original_jobs)
        self.jobs.JOB_RESULTS.clear()
        self.jobs.JOB_RESULTS.update(self.original_results)
        self.jobs.LIVE_SUBSCRIBERS.clear()
        self.jobs.LIVE_SUBSCRIBERS.update(self.original_subscribers)
        self.override.stop()
        self.temporary.cleanup()

    def make_manifest(
        self, dataset_id: str, source_type: str = "upload", count: int = 3
    ) -> DatasetManifest:
        manifest = DatasetManifest(
            id=dataset_id,
            name="Inspection test",
            source_type=source_type,
            source_path=self.temporary.name,
            created_at=datetime.now(timezone.utc),
            sample_count=count,
            image_count=0,
            categories={"good": count},
            channels={},
            samples=[
                SampleRecord(
                    id=f"sample-{i}",
                    position=i,
                    wt_index=1,
                    category="good",
                    base_name=f"Frame{i}",
                    metadata=FilenameMetadata(),
                    images={
                        channel: ImageRecord(
                            channel=channel, filename=f"Frame{i}.{channel}.bmp",
                            absolute_path=f"Frame{i}.{channel}.bmp",
                            relative_path=f"Frame{i}.{channel}.bmp",
                        )
                        for channel in ("h", "d", "n", "p")
                    },
                )
                for i in range(1, count + 1)
            ],
        )
        save_manifest(manifest)
        return manifest

    def channel_results(
        self, sample: SampleRecord, channels: list[str] | None
    ) -> list[ChannelInspection]:
        return [
            ChannelInspection(
                channel="h",
                image_path="test.bmp",
                status="OK",
                defects=[],
                engine="test-only",
                elapsed_ms=0.123,
            )
        ]

    def sample_result(
        self, manifest: DatasetManifest, index: int, status: str = "OK"
    ) -> SampleInspection:
        sample = manifest.samples[index]
        return SampleInspection(
            dataset_id=manifest.id,
            sample_id=sample.id,
            position=sample.position,
            wt_index=sample.wt_index,
            category=sample.category,
            status=status,
            channels=self.channel_results(sample, None),
            defects=[],
            created_at=datetime.now(timezone.utc),
        )

    async def test_manual_results_share_merge_deduplicate_and_leave_disk_unchanged(
        self,
    ) -> None:
        first = asyncio.Queue(maxsize=200)
        second = asyncio.Queue(maxsize=200)
        self.jobs.LIVE_SUBSCRIBERS.update({first, second})
        path = Path(self.temporary.name) / "results" / f"{self.manifest.id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            self.sample_result(self.manifest, 0).model_dump_json() + "\n",
            encoding="utf-8",
        )
        original = path.read_bytes()
        manual = self.sample_result(self.manifest, 1, "NOK")
        self.jobs.publish_single_inspection(self.manifest, manual)
        left = first.get_nowait()
        right = second.get_nowait()
        self.assertEqual(left, right)
        self.assertEqual(left["type"], "snapshot")
        self.assertEqual(left, self.jobs.live_snapshot())
        self.assertEqual(left["job"]["status"], "completed")
        self.assertEqual(left["job"]["total"], 3)
        self.assertEqual(left["job"]["completed"], 2)
        self.assertEqual(
            left["job"]["summary"], {"OK": 1, "NOK": 1, "WARN": 0, "yield": 50.0}
        )
        self.assertEqual(left["results"][-1]["sample_id"], manual.sample_id)
        repeated = self.sample_result(self.manifest, 1, "OK")
        self.jobs.publish_single_inspection(self.manifest, repeated)
        update = first.get_nowait()
        self.assertEqual(update, second.get_nowait())
        self.assertNotEqual(update["job"]["id"], left["job"]["id"])
        self.assertEqual(update["job"]["completed"], 2)
        self.assertEqual(update["results"][-1]["status"], "OK")
        self.assertEqual(update["job"]["summary"]["NOK"], 0)
        # Prefer the latest live baseline: disk only contains sample 1.
        self.jobs.publish_single_inspection(
            self.manifest, self.sample_result(self.manifest, 2)
        )
        late = self.jobs.live_snapshot()
        self.assertEqual(
            [row["sample_id"] for row in late["results"]],
            ["sample-1", "sample-2", "sample-3"],
        )
        self.assertEqual(path.read_bytes(), original)

    async def test_manual_setup_active_batch_and_cancelled_pending_task_are_ignored(
        self,
    ) -> None:
        setup = self.make_manifest("setup", source_type="setup-upload")
        before = self.jobs.live_snapshot()["sequence"]
        self.jobs.publish_single_inspection(setup, self.sample_result(setup, 0))
        self.assertEqual(len(self.jobs.JOBS), 0)
        self.assertEqual(self.jobs.live_snapshot()["sequence"], before)
        batch = self.jobs.new_job(self.manifest.id, 3)
        before = self.jobs.live_snapshot()["sequence"]
        other = self.make_manifest("other")
        self.jobs.publish_single_inspection(other, self.sample_result(other, 0))
        self.assertEqual(len(self.jobs.JOBS), 1)
        self.assertEqual(self.jobs.live_snapshot()["sequence"], before)
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], batch.id)
        # Completing that batch cannot expose a newer terminal manual job.
        batch.status = "completed"
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], batch.id)
        batch.status = "cancelled"
        release = asyncio.Event()
        pending = asyncio.create_task(release.wait())
        self.jobs.TASKS[batch.id] = pending
        try:
            self.jobs.publish_single_inspection(other, self.sample_result(other, 0))
            self.assertEqual(len(self.jobs.JOBS), 1)
            self.assertEqual(self.jobs.live_snapshot()["sequence"], before)
        finally:
            release.set()
            await pending
            self.jobs.TASKS.pop(batch.id, None)
        self.jobs.publish_single_inspection(other, self.sample_result(other, 0))
        self.assertEqual(self.jobs.live_snapshot()["job"]["dataset_id"], other.id)

    async def test_manual_route_response_and_live_late_join_keep_existing_api_contract(
        self,
    ) -> None:
        from app.api import routes
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(routes.router)
        with (
            TestClient(app) as client,
            client.websocket_connect("/api/v1/ws/inspection") as first,
        ):
            first.receive_json()
            with client.websocket_connect("/api/v1/ws/inspection") as second:
                second.receive_json()
                with (
                    patch(
                        "app.api.endpoints.inspection.inspect_sample",
                        self.channel_results,
                    ),
                    patch.object(routes.storage_service, "enqueue_store"),
                ):
                    completed = client.post(
                        f"/api/v1/inspect/{self.manifest.id}/sample/sample-1", json={}
                    )
                self.assertEqual(completed.status_code, 200)
                response = completed.json()
                self.assertEqual(response["sample_id"], "sample-1")
                self.assertNotIn("job", response)
                shared = first.receive_json()
                self.assertEqual(shared, second.receive_json())
                self.assertEqual(shared["results"], [response])
                with client.websocket_connect("/api/v1/ws/inspection") as late:
                    self.assertEqual(late.receive_json(), shared)
                self.assertFalse(
                    (
                        Path(self.temporary.name)
                        / "results"
                        / f"{self.manifest.id}.jsonl"
                    ).exists()
                )

    async def test_two_viewers_receive_identical_results_and_terminal_state(
        self,
    ) -> None:
        first = asyncio.Queue(maxsize=200)
        second = asyncio.Queue(maxsize=200)
        self.jobs.LIVE_SUBSCRIBERS.update({first, second})
        job = self.jobs.new_job(self.manifest.id, 3)
        legacy = asyncio.Queue(maxsize=200)
        self.jobs.SUBSCRIBERS[job.id].add(legacy)
        try:
            with (
                patch.object(self.jobs, "inspect_sample", self.channel_results),
                patch.object(self.jobs, "enqueue_store"),
            ):
                await self.jobs.run_job(job.id, None, None, 0)
            left = [first.get_nowait() for _ in range(first.qsize())]
            right = [second.get_nowait() for _ in range(second.qsize())]
            self.assertEqual(left, right)
            self.assertEqual(
                [row["type"] for row in left],
                [
                    "started",
                    "progress",
                    "result",
                    "progress",
                    "result",
                    "progress",
                    "result",
                    "completed",
                ],
            )
            self.assertEqual(
                [row["result"]["position"] for row in left if row["type"] == "result"],
                [1, 2, 3],
            )
            self.assertEqual(
                [row["sequence"] for row in left],
                sorted({row["sequence"] for row in left}),
            )
            self.assertTrue(all(row["current_job_id"] == job.id for row in left))
            # Existing per-job subscribers keep their original contract.
            old = legacy.get_nowait()
            self.assertEqual(old["type"], "progress")
            self.assertNotIn("sequence", old)
            snapshot = self.jobs.live_snapshot()
            self.assertEqual(snapshot["job"]["status"], "completed")
            self.assertEqual(len(snapshot["results"]), 3)
            self.assertEqual(snapshot["sequence"], left[-1]["sequence"])
        finally:
            self.jobs.SUBSCRIBERS.pop(job.id, None)

    async def test_late_join_snapshot_excludes_uncommitted_disk_frame(self) -> None:
        job = self.jobs.new_job(self.manifest.id, 3)
        entered = threading.Event()
        release = threading.Event()

        def blocked_store(*args: object) -> None:
            entered.set()
            release.wait(timeout=3)

        with (
            patch.object(self.jobs, "inspect_sample", self.channel_results),
            patch.object(self.jobs, "enqueue_store", blocked_store),
        ):
            task = asyncio.create_task(self.jobs.run_job(job.id, None, None, 0))
            try:
                for _ in range(1000):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.001)
                self.assertTrue(entered.is_set())
                # The result has been written but is not committed/published.
                self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 1)
                late = self.jobs.live_snapshot()
                self.assertEqual(late["job"]["completed"], 0)
                self.assertEqual(late["results"], [])
            finally:
                release.set()
                await task
        joined = self.jobs.live_snapshot()
        self.assertEqual(joined["job"]["completed"], len(joined["results"]))

    async def test_rerun_starts_empty_live_but_preserves_completed_results(self) -> None:
        old = self.jobs.new_job(self.manifest.id, 3)
        with (
            patch.object(self.jobs, "inspect_sample", self.channel_results),
            patch.object(self.jobs, "enqueue_store"),
        ):
            await self.jobs.run_job(old.id, None, None, 0)
        self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 3)
        newer = self.jobs.new_job(self.manifest.id, 3)
        snapshot = self.jobs.live_snapshot()
        self.assertEqual(snapshot["job"]["id"], newer.id)
        self.assertEqual(snapshot["job"]["status"], "queued")
        self.assertEqual(snapshot["results"], [])
        self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 3)
        from app.persistence.inspection_runs import run_result_path
        from app.persistence.results import read_result_file

        self.assertEqual(len(read_result_file(run_result_path(old.id))), 3)

    async def test_resume_uses_saved_run_after_restart_and_skips_committed_lenses(self) -> None:
        from app.api.endpoints import inspection as routes
        from app.persistence.inspection_runs import load_run, run_result_path
        from app.persistence.results import read_result_file

        inspected = []

        def infer(sample, channels):
            inspected.append(sample.id)
            return self.channel_results(sample, channels)

        with patch.object(self.jobs, "inspect_sample", infer), patch.object(self.jobs, "enqueue_store"):
            old = await routes.inspect_run(self.manifest.id, RunInspectionRequest(delay_ms=0))
            await self.jobs.TASKS[old.id]
            job = await routes.inspect_run(self.manifest.id, RunInspectionRequest(delay_ms=1000))
            task = self.jobs.TASKS[job.id]
            for _ in range(1000):
                if job.completed:
                    break
                await asyncio.sleep(.001)
            self.assertEqual(job.completed, 1)
            self.jobs.cancel_job(job.id)
            await task
            self.assertEqual(load_run(job.id).job.status, "cancelled")
            self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 3)
            self.jobs.JOBS.clear()
            self.jobs.JOB_RESULTS.clear()
            resumed = await routes.inspect_run(
                self.manifest.id, RunInspectionRequest(delay_ms=0), resume=job.id,
            )
            self.assertEqual(resumed.id, job.id)
            self.assertEqual(resumed.completed, 1)
            await self.jobs.TASKS[resumed.id]

        self.assertEqual(inspected, ["sample-1", "sample-2", "sample-3"] * 2)
        self.assertEqual(load_run(job.id).job.status, "completed")
        self.assertEqual(len(read_result_file(run_result_path(old.id))), 3)
        self.assertEqual(len(read_result_file(run_result_path(job.id))), 3)
        self.assertEqual(self.jobs.get_results(self.manifest.id), read_result_file(run_result_path(job.id)))

    async def test_preflight_reports_missing_and_unidentified_channels_before_start(self) -> None:
        from fastapi import HTTPException
        from app.api.endpoints import inspection as routes

        sample = self.manifest.samples[0]
        sample.images["default"] = sample.images.pop("p")
        save_manifest(self.manifest)
        with patch.object(routes, "inspection_input_profile", return_value=({"h", "d", "n", "p"}, {})):
            with self.assertRaises(HTTPException) as failure:
                await routes.inspect_run(self.manifest.id, RunInspectionRequest())
        self.assertEqual(failure.exception.status_code, 422)
        self.assertIn("missing P", failure.exception.detail)
        self.assertIn("unidentified illumination suffix", failure.exception.detail)
        self.assertFalse(self.jobs.JOBS)

    async def test_reinspect_preserves_results_created_before_run_history(self) -> None:
        from app.api.endpoints import inspection as routes
        from app.persistence.inspection_runs import dataset_runs, run_result_path
        from app.persistence.results import append_result, read_result_file, result_path

        append_result(result_path(self.manifest.id), self.sample_result(self.manifest, 0, "NOK"))
        with patch.object(self.jobs, "inspect_sample", self.channel_results), patch.object(self.jobs, "enqueue_store"):
            job = await routes.inspect_run(self.manifest.id, RunInspectionRequest(delay_ms=0))
            await self.jobs.TASKS[job.id]
        records = dataset_runs(self.manifest.id)
        self.assertEqual([record.kind for record in records], ["batch", "legacy"])
        self.assertEqual(self.jobs.get_results(self.manifest.id)[0]["status"], "OK")
        self.assertEqual(read_result_file(run_result_path(records[1].job.id))[0]["status"], "NOK")

    async def test_active_job_switch_setup_exclusion_and_deleted_history(self) -> None:
        first = self.jobs.new_job(self.manifest.id, 3)
        other = self.make_manifest("dataset-b")
        second = self.jobs.new_job(other.id, 3)
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], second.id)
        second.status = "completed"
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], first.id)
        first.status = "completed"
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], second.id)
        setup = self.make_manifest("setup", source_type="setup-upload")
        self.jobs.new_job(setup.id, 3)
        self.assertEqual(self.jobs.live_snapshot()["job"]["id"], second.id)
        for path in (Path(self.temporary.name) / "catalogs").glob("*.json"):
            path.unlink()
        self.jobs.history_cleared()
        self.assertIsNone(self.jobs.live_snapshot()["job"])
        self.assertEqual(self.jobs.live_snapshot()["results"], [])

    async def test_overflow_requires_resnapshot_not_missing_frames(self) -> None:
        queue = asyncio.Queue(maxsize=1)
        self.jobs.LIVE_SUBSCRIBERS.add(queue)
        job = self.jobs.new_job(self.manifest.id, 3)
        await self.jobs.publish(
            job.id, {"type": "progress", "job": job.model_dump(mode="json")}
        )
        marker = queue.get_nowait()
        self.assertEqual(marker["type"], "resync")
        self.assertEqual(marker["sequence"], self.jobs.live_snapshot()["sequence"])

    async def test_duplicate_concurrent_start_is_idempotent_but_other_dataset_can_run(
        self,
    ) -> None:
        from app.api import routes

        other = self.make_manifest("dataset-b")
        with patch("app.api.endpoints.inspection.start_job") as start:
            created = await asyncio.gather(
                *(
                    routes.inspect_run(self.manifest.id, RunInspectionRequest())
                    for _ in range(8)
                )
            )
            self.assertEqual(len({job.id for job in created}), 1)
            self.assertEqual(start.call_count, 1)
            different = await routes.inspect_run(other.id, RunInspectionRequest())
            self.assertNotEqual(different.id, created[0].id)
            self.assertEqual(start.call_count, 2)

    async def test_slow_socket_receives_full_resnapshot_after_queue_overflow(
        self,
    ) -> None:
        from app.api.routes import inspection_socket

        class SlowSocket:
            def __init__(self) -> None:
                self.sent: list[dict] = []
                self.initial_entered = asyncio.Event()
                self.release = asyncio.Event()
                self.incoming = asyncio.Queue()

            async def accept(self) -> None:
                pass

            async def receive(self) -> dict:
                return await self.incoming.get()

            async def send_json(self, payload: dict) -> None:
                self.sent.append(payload)
                if len(self.sent) == 1:
                    self.initial_entered.set()
                    await self.release.wait()

        socket = SlowSocket()
        task = asyncio.create_task(inspection_socket(socket))
        await socket.initial_entered.wait()
        try:
            many = self.make_manifest("overflow-dataset", count=110)
            job = self.jobs.new_job(many.id, 110)
            with (
                patch.object(self.jobs, "inspect_sample", self.channel_results),
                patch.object(self.jobs, "enqueue_store"),
            ):
                await self.jobs.run_job(job.id, None, None, 0)
            socket.release.set()
            for _ in range(1000):
                if any(
                    row["type"] == "snapshot" and row.get("job") is not None
                    for row in socket.sent
                ):
                    break
                await asyncio.sleep(0.001)
            resynced = [
                row
                for row in socket.sent
                if row["type"] == "snapshot" and row.get("job") is not None
            ]
            self.assertEqual(len(resynced), 1)
            self.assertEqual(len(resynced[0]["results"]), 110)
            self.assertEqual(resynced[0]["job"]["completed"], 110)
            self.assertEqual(resynced[0]["job"]["status"], "completed")
            self.assertEqual(
                resynced[0]["sequence"], self.jobs.live_snapshot()["sequence"]
            )
        finally:
            socket.release.set()
            await socket.incoming.put({"type": "websocket.disconnect"})
            await asyncio.wait_for(task, timeout=2)
        self.assertEqual(len(self.jobs.LIVE_SUBSCRIBERS), 0)

    async def test_cancelled_frame_finishes_before_same_dataset_can_restart(
        self,
    ) -> None:
        from app.api import routes
        from app.services import system_state
        from fastapi import HTTPException

        entered = threading.Event()
        release = threading.Event()

        def blocked_inspect(
            sample: SampleRecord, channels: list[str] | None
        ) -> list[ChannelInspection]:
            entered.set()
            release.wait(timeout=3)
            return self.channel_results(sample, channels)

        with (
            patch.object(self.jobs, "inspect_sample", blocked_inspect),
            patch.object(self.jobs, "enqueue_store"),
        ):
            initial = await routes.inspect_run(self.manifest.id, RunInspectionRequest())
            initial_task = self.jobs.TASKS[initial.id]
            try:
                for _ in range(1000):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.001)
                self.assertTrue(entered.is_set())
                await routes.cancel(initial.id)
                with self.assertRaises(HTTPException) as rejected:
                    await routes.inspect_run(self.manifest.id, RunInspectionRequest())
                self.assertEqual(rejected.exception.status_code, 409)
                self.assertIn("current inspection frame", rejected.exception.detail)
                self.assertEqual(len(self.jobs.JOBS), 1)
                with patch.object(
                    system_state,
                    "SESSION",
                    UserSession(
                        username="admin-test", role="Administrator", logged_in=True
                    ),
                ):
                    with self.assertRaises(HTTPException) as clearing:
                        await routes.clear_history()
                self.assertEqual(clearing.exception.status_code, 409)
                self.assertIn("current inspection frame", clearing.exception.detail)
                self.assertTrue(
                    (
                        Path(self.temporary.name)
                        / "catalogs"
                        / f"{self.manifest.id}.json"
                    ).exists()
                )
            finally:
                release.set()
                await initial_task
            self.assertEqual(initial.status, "cancelled")
            self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 1)
            retry = await routes.inspect_run(
                self.manifest.id, RunInspectionRequest(delay_ms=0)
            )
            self.assertNotEqual(retry.id, initial.id)
            await self.jobs.TASKS[retry.id]
            self.assertEqual(retry.status, "completed")
            self.assertEqual(len(self.jobs.get_results(self.manifest.id)), 3)
            with patch.object(
                system_state,
                "SESSION",
                UserSession(
                    username="admin-test", role="Administrator", logged_in=True
                ),
            ):
                cleared = await routes.clear_history()
            self.assertTrue(cleared["ok"])
            self.assertEqual(
                list((Path(self.temporary.name) / "results").glob("*.jsonl")), []
            )
            self.assertIsNone(self.jobs.live_snapshot()["job"])

    async def test_terminal_snapshot_and_history_clear_reach_every_viewer(self) -> None:
        from app.api.routes import router
        from app.services import system_state
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(router)
        with (
            TestClient(app) as client,
            client.websocket_connect("/api/v1/ws/inspection") as first,
        ):
            first.receive_json()
            with patch("app.api.endpoints.inspection.start_job"):
                job = client.post(
                    f"/api/v1/inspect/{self.manifest.id}/run", json={}
                ).json()
            self.assertEqual(first.receive_json()["type"], "started")
            with (
                patch.object(self.jobs, "inspect_sample", self.channel_results),
                patch.object(self.jobs, "enqueue_store"),
            ):
                client.portal.call(self.jobs.run_job, job["id"], None, None, 0)
            observed = [first.receive_json() for _ in range(7)]
            self.assertEqual(observed[-1]["type"], "completed")
            # An operator on another PC can observe an inspection started by
            # an admin; the stream deliberately does not depend on session.
            with patch.object(
                system_state,
                "SESSION",
                UserSession(username="tester", role="Operator", logged_in=True),
            ):
                with client.websocket_connect("/api/v1/ws/inspection") as second:
                    late = second.receive_json()
                    self.assertEqual(late["job"]["status"], "completed")
                    self.assertEqual(
                        [row["position"] for row in late["results"]], [1, 2, 3]
                    )
                    with patch.object(
                        system_state,
                        "SESSION",
                        UserSession(
                            username="admin-test", role="Administrator", logged_in=True
                        ),
                    ):
                        cleared = client.post("/api/v1/history/clear")
                    self.assertEqual(cleared.status_code, 200)
                    left = first.receive_json()
                    right = second.receive_json()
                    self.assertEqual(left, right)
                    self.assertEqual(left["type"], "snapshot")
                    self.assertIsNone(left["job"])
                    self.assertEqual(left["results"], [])
                    self.assertEqual(
                        client.get("/api/v1/inspection/live").json()["results"], []
                    )

    async def test_http_discovery_websocket_join_reconnect_and_cleanup(self) -> None:
        from app.api.routes import router
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(router)
        with TestClient(app) as client:
            with client.websocket_connect("/api/v1/ws/inspection") as first:
                initial = first.receive_json()
                self.assertEqual(initial["type"], "snapshot")
                self.assertIsNone(initial["job"])
                with patch("app.api.endpoints.inspection.start_job") as start:
                    response = client.post(
                        f"/api/v1/inspect/{self.manifest.id}/run", json={}
                    )
                    repeated = client.post(
                        f"/api/v1/inspect/{self.manifest.id}/run", json={}
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["id"], repeated.json()["id"])
                    self.assertEqual(start.call_count, 1)
                event = first.receive_json()
                self.assertEqual(event["type"], "started")
                with client.websocket_connect("/api/v1/ws/inspection") as second:
                    late = second.receive_json()
                    self.assertEqual(late["job"]["id"], event["job"]["id"])
                    self.assertEqual(late["sequence"], event["sequence"])
                    discovered = client.get("/api/v1/inspection/live")
                    self.assertEqual(discovered.status_code, 200)
                    self.assertEqual(discovered.headers["cache-control"], "no-store")
                    self.assertEqual(discovered.json(), late)
                    unchanged = client.get(
                        "/api/v1/inspection/live",
                        params={
                            "stream_id": late["stream_id"],
                            "after_sequence": late["sequence"],
                        },
                    )
                    self.assertEqual(
                        unchanged.json(),
                        {
                            "type": "heartbeat",
                            "stream_id": late["stream_id"],
                            "sequence": late["sequence"],
                            "current_job_id": late["job"]["id"],
                        },
                    )
                    self.assertEqual(
                        client.get(
                            "/api/v1/inspection/live?after_sequence=-1"
                        ).status_code,
                        422,
                    )
                    # A backend process change must force a full snapshot even
                    # if the numerical sequence happens to be the same.
                    restarted = client.get(
                        "/api/v1/inspection/live",
                        params={
                            "stream_id": "previous-process",
                            "after_sequence": late["sequence"],
                        },
                    )
                    self.assertEqual(restarted.json()["type"], "snapshot")
                with client.websocket_connect("/api/v1/ws/inspection") as reconnected:
                    self.assertEqual(reconnected.receive_json(), late)
            # TestClient waits for the socket application's finally block.
            self.assertEqual(len(self.jobs.LIVE_SUBSCRIBERS), 0)


if __name__ == "__main__":
    unittest.main()
