"""Authenticated application diagnostics and explicit storage checks."""

import sqlite3
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Response

from app.api.dependencies import _require, _require_setup
from app.core.camera_operations import camera_inspection_active
from app.core.engine_workers import engine_workers
from app.core.workers import WorkLane, run_worker
from app.models.diagnostics import (
    RecordingRetry,
    StorageValidation,
    WorkstationDiagnostic,
)
from app.services import storage_service
from app.services import workstation_diagnostics as diagnostics
from app.services.frame_inspection import frame_transaction
from app.services.jobs import JOBS, TASKS

router = APIRouter()


@router.get("/diagnostics/status", response_model=WorkstationDiagnostic)
def workstation_status(response: Response):
    _require("Operator")
    response.headers["Cache-Control"] = "no-store"
    return diagnostics.snapshot()


@router.post("/diagnostics/storage/check", response_model=StorageValidation)
def validate_storage(response: Response):
    _require("Service")
    _require_setup()
    response.headers["Cache-Control"] = "no-store"
    return StorageValidation(
        checked_at=datetime.now(timezone.utc),
        storage=diagnostics.storage_checks(write_test=True),
    )


def _require_idle_inspection() -> None:
    if (
        camera_inspection_active()
        or engine_workers.snapshot()["active_frames"]
        or any(job.status in {"running", "queued"} for job in tuple(JOBS.values()))
        or any(not task.done() for task in tuple(TASKS.values()))
    ):
        raise HTTPException(409, "Stop inspection before this maintenance operation")


@router.post("/diagnostics/recording/retry", response_model=RecordingRetry)
async def retry_recording(response: Response):
    _require("Service")
    _require_setup()
    _require_idle_inspection()
    response.headers["Cache-Control"] = "no-store"
    async with frame_transaction():
        _require_setup()
        _require_idle_inspection()
        try:
            retried = await run_worker(
                WorkLane.RECORDING, storage_service.retry_failed_recordings
            )
        except (OSError, RuntimeError, sqlite3.Error) as error:
            raise HTTPException(
                503,
                "Unable to retry recording. Requests remain queued; check System Messages and restart after correcting storage.",
            ) from error
    current = diagnostics.recording_diagnostic()
    return RecordingRetry(
        retried_lenses=retried,
        pending_lenses=current.pending_lenses,
        failed_lenses=current.failed_lenses,
    )


@router.get("/diagnostics/bundle")
def download_diagnostics():
    _require("Administrator")
    return Response(
        content=diagnostics.diagnostic_bundle(diagnostics.snapshot()),
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="BV4CAM-diagnostics.zip"',
            "X-Content-Type-Options": "nosniff",
        },
    )
