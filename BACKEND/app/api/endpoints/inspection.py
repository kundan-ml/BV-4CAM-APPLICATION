"""Inspection HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile

from app.api.dependencies import _manifest, _sample
from app.core.config import settings
from app.core.workers import WorkLane, run_worker
from app.models.inspection import JobState, RunInspectionRequest, SampleInspection
from app.services import storage_service
from app.services.bv_scripts import available_scripts, validate_requested_script
from app.services.frame_inspection import (
    frame_transaction,
    run_frame_step,
    run_recording_step,
)
from app.services.halcon_adapter import BRIDGE, inspect_frame_paths, inspect_sample
from app.services.jobs import (
    JOBS,
    TASKS,
    cancel_job,
    get_results,
    live_snapshot,
    new_job,
    publish_single_inspection,
    start_job,
)

router = APIRouter()


@router.post("/inspect/frame")
async def inspect_frame(
    bright_field: UploadFile = File(...),
    dark_field: UploadFile = File(...),
    spot: UploadFile = File(...),
    phase_contrast: UploadFile = File(...),
):
    """Inspect one synchronized four-camera frame set.

    This is the camera integration boundary: one request equals one lens and
    one HALCON execution. Folder jobs call the same bridge sequentially for
    each logical lens rather than passing a directory to HALCON.
    """
    uploads = {"h": bright_field, "d": dark_field, "n": spot, "p": phase_contrast}
    with tempfile.TemporaryDirectory(
        prefix="lens-frame-", dir=settings.storage_path
    ) as temporary:
        paths = {}
        for channel, upload in uploads.items():
            suffix = Path(upload.filename or "frame.tif").suffix.lower()
            if suffix not in {".tif", ".tiff", ".bmp"}:
                raise HTTPException(415, f"Unsupported {channel} image format")
            target = Path(temporary) / f"{channel}{suffix}"
            with target.open("wb") as output:
                # Keep large TIFF copies off the event loop, and wait for an
                # in-flight copy before cancellation can remove its temp file.
                await run_worker(WorkLane.IO, shutil.copyfileobj, upload.file, output)
            paths[channel] = str(target)
        async with frame_transaction():
            try:
                result = await run_frame_step(inspect_frame_paths, paths)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            response = {
                "frame_id": uuid.uuid4().hex[:16],
                "processed_at": datetime.now(timezone.utc),
                **result,
            }
    return response


@router.post(
    "/inspect/{dataset_id}/sample/{sample_id}", response_model=SampleInspection
)
async def inspect_one(
    dataset_id: str, sample_id: str, req: RunInspectionRequest | None = None
):
    try:
        validate_requested_script(
            req.script if req else None, req.lens_type if req else None
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    m = _manifest(dataset_id)
    s = _sample(m, sample_id)
    async with frame_transaction():
        try:
            rows = await run_frame_step(
                inspect_sample, s, req.channels if req else None
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        statuses = {r.status for r in rows}
        status = "NOK" if "NOK" in statuses else "WARN" if "WARN" in statuses else "OK"
        result = SampleInspection(
            dataset_id=m.id,
            sample_id=s.id,
            position=s.position,
            wt_index=s.wt_index,
            category=s.category,
            status=status,
            expected_label=s.metadata.defect_label,
            channels=rows,
            defects=[d for r in rows for d in r.defects],
            created_at=datetime.now(timezone.utc),
        )
        await run_recording_step(storage_service.enqueue_store, m, s, result)
        publish_single_inspection(m, result)
    return result


@router.post("/inspect/{dataset_id}/run", response_model=JobState)
async def inspect_run(dataset_id: str, req: RunInspectionRequest):
    try:
        validate_requested_script(req.script, req.lens_type)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    # Multiple tabs may press Run together. One dataset must have only one
    # writer; returning its active job preserves the existing response shape.
    for active in reversed(JOBS.values()):
        if active.dataset_id == dataset_id and active.status in {"queued", "running"}:
            return active
    # Cancellation stops after the current HALCON frame. Do not let a fresh
    # run truncate its output file while the cancelled task can still write.
    for job_id, task in TASKS.items():
        previous = JOBS.get(job_id)
        if (
            previous is not None
            and previous.dataset_id == dataset_id
            and not task.done()
        ):
            raise HTTPException(
                409,
                "Please wait for the current inspection frame to finish before starting this dataset again",
            )
    m = _manifest(dataset_id)
    total = min(len(m.samples), req.max_samples) if req.max_samples else len(m.samples)
    job = new_job(dataset_id, total)
    start_job(
        job.id,
        req.channels,
        req.max_samples,
        req.delay_ms if req.delay_ms is not None else settings.default_job_delay_ms,
    )
    return job


@router.get("/bv/scripts")
def bv_scripts():
    return {"scripts": available_scripts(getattr(BRIDGE, "version", "unknown"))}


@router.post("/jobs/{job_id}/cancel", response_model=JobState)
async def cancel(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "Unknown job")
    return cancel_job(job_id)


@router.get("/jobs/{job_id}", response_model=JobState)
def job(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "Unknown job")
    return JOBS[job_id]


@router.get("/inspection/live")
async def inspection_live(
    response: Response,
    after_sequence: int | None = Query(default=None, ge=0),
    stream_id: str | None = None,
):
    """Discover the same current inspection from every tab/user/computer."""
    response.headers["Cache-Control"] = "no-store"
    return live_snapshot(after_sequence=after_sequence, stream_id=stream_id)


@router.get("/results/{dataset_id}")
def results(dataset_id: str, limit: int = 1000):
    return {"items": get_results(dataset_id, limit)}
