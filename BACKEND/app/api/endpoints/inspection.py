"""Inspection HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api.dependencies import _manifest, _require, _sample
from app.core.config import settings
from app.core.data_operations import run_data_io
from app.core.identifiers import validate_dataset_id
from app.core.workers import WorkLane, run_worker
from app.models.inspection import JobState, RunInspectionRequest, SampleInspection
from app.persistence.job_archive import cancel_archived_job
from app.services import storage_service, system_state
from app.services.bv_scripts import available_scripts, validate_requested_script
from app.services.dataset_uploads import copy_frame_upload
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
    check_job_admission,
    compact_completed_jobs,
    get_job,
    get_results,
    live_snapshot,
    manual_baseline,
    new_job,
    publish_single_inspection,
    start_job,
)
from app.services.output_storage import (
    output_folder,
    save_image_set,
    save_inspection_images,
)

router = APIRouter()


@router.post("/inspect/frame")
async def inspect_frame(
    bright_field: UploadFile | None = File(default=None),
    dark_field: UploadFile | None = File(default=None),
    spot: UploadFile | None = File(default=None),
    phase_contrast: UploadFile | None = File(default=None),
):
    """Inspect one lens with one to four actual illumination images.

    This is the camera integration boundary: one request equals one lens and
    one inspection execution. HALCON still requires all four inputs; ML uses
    its explicitly configured illuminations. Folder jobs run sequentially for
    each logical lens rather than passing a directory to HALCON.
    """
    _require("Operator")
    uploads = {
        channel: upload
        for channel, upload in {
            "h": bright_field,
            "d": dark_field,
            "n": spot,
            "p": phase_contrast,
        }.items()
        if isinstance(upload, StarletteUploadFile)
    }
    if not uploads:
        raise HTTPException(
            422,
            "Provide at least one illumination image (bright_field=h, dark_field=d, spot=n, phase_contrast=p)",
        )
    with tempfile.TemporaryDirectory(
        prefix="lens-frame-", dir=settings.storage_path
    ) as temporary:
        paths = {}
        remaining = settings.max_frame_mb * 1024 * 1024
        for channel, upload in uploads.items():
            suffix = Path(upload.filename or "frame.tif").suffix.lower()
            if suffix not in {".tif", ".tiff", ".bmp"}:
                raise HTTPException(415, f"Unsupported {channel} image format")
            target = Path(temporary) / f"{channel}{suffix}"
            with target.open("wb") as output:
                # Keep large TIFF copies off the event loop, and wait for an
                # in-flight copy before cancellation can remove its temp file.
                copied = await run_worker(
                    WorkLane.IO, copy_frame_upload, upload.file, output, remaining
                )
                remaining -= copied
            paths[channel] = str(target)
        async with frame_transaction():
            frame_id = uuid.uuid4().hex[:16]
            try:
                if system_state.SYSTEM_SETTINGS.output_directory:
                    await run_worker(
                        WorkLane.IO,
                        save_image_set,
                        output_folder("Inspection Images") / frame_id,
                        {channel: Path(path) for channel, path in paths.items()},
                    )
                result = await run_frame_step(inspect_frame_paths, paths)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            response = {
                "frame_id": frame_id,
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
    _require("Operator")
    try:
        validate_requested_script(
            req.script if req else None, req.lens_type if req else None
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    m = _manifest(dataset_id)
    s = _sample(m, sample_id)
    check_job_admission()
    async with frame_transaction():
        # A waiting request may have been admitted before an archive failure.
        check_job_admission()
        try:
            if system_state.SYSTEM_SETTINGS.output_directory:
                await run_worker(WorkLane.IO, save_inspection_images, dataset_id, s)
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
        baseline = await manual_baseline(m)
        publish_single_inspection(m, result, baseline)
    await compact_completed_jobs()
    return result


@router.post("/inspect/{dataset_id}/run", response_model=JobState)
async def inspect_run(dataset_id: str, req: RunInspectionRequest):
    _require("Operator")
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
    check_job_admission()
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
    _require("Operator")
    if job_id in JOBS:
        return cancel_job(job_id)
    archived = await run_data_io(cancel_archived_job, job_id)
    if archived is None:
        raise HTTPException(404, "Unknown job")
    return archived


@router.get("/jobs/{job_id}", response_model=JobState)
async def job(job_id: str):
    record = JOBS.get(job_id)
    if record is None:
        record = await run_data_io(get_job, job_id)
    if record is None:
        raise HTTPException(404, "Unknown job")
    return record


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
async def results(dataset_id: str, limit: int = 1000):
    try:
        validate_dataset_id(dataset_id)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"items": await run_data_io(get_results, dataset_id, limit)}
