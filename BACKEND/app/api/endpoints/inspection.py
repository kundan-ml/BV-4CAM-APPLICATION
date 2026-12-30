"""Inspection HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api.dependencies import _manifest, _require, _sample
from app.core.config import settings
from app.core.data_operations import run_data_io
from app.core.identifiers import validate_dataset_id
from app.core.workers import WorkLane, run_worker
from app.models.inspection import (
    DefectPrediction,
    JobState,
    RunInspectionRequest,
    SampleInspection,
)
from app.persistence.inspection_runs import (
    BatchRun,
    dataset_runs,
    load_run,
    run_result_path,
)
from app.persistence.job_archive import cancel_archived_job
from app.persistence.results import read_result_file
from app.recording.class_folders import inspection_timestamp
from app.recording.export import InspectionImages, export_uploaded_frame
from app.services import storage_service, system_state
from app.services.bv_scripts import available_scripts, validate_requested_script
from app.services.dataset_uploads import copy_frame_upload
from app.services.frame_inspection import (
    frame_transaction,
    run_frame_step,
    run_recording_step,
)
from app.services.halcon_adapter import (
    BRIDGE,
    inspect_frame_paths,
    inspect_sample,
    inspection_input_profile,
    validate_inspection_inputs,
    validate_paired_frame_filenames,
)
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
    ordered_samples,
    prepare_resume,
    publish_single_inspection,
    resume_job,
    start_job,
)
from app.services.output_storage import output_folder

router = APIRouter()
_PREPARING_RESUME: set[str] = set()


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
            target = Path(temporary) / f"frame.{channel}{suffix}"
            with target.open("wb") as output:
                # Keep large TIFF copies off the event loop, and wait for an
                # in-flight copy before cancellation can remove its temp file.
                copied = await run_worker(
                    WorkLane.IO, copy_frame_upload, upload.file, output, remaining
                )
                remaining -= copied
            paths[channel] = str(target)
        frame_id = uuid.uuid4().hex[:16]
        try:
            async with frame_transaction():
                await run_frame_step(
                    validate_paired_frame_filenames,
                    {
                        channel: upload.filename or ""
                        for channel, upload in uploads.items()
                    },
                )
                result = await run_frame_step(inspect_frame_paths, paths)
                processed_at = datetime.now(timezone.utc)
            if system_state.SYSTEM_SETTINGS.output_directory:
                stamp = inspection_timestamp(processed_at)
                target = output_folder("Inspection Images") / f"{stamp}_{frame_id}"
                export = InspectionImages(
                    target=target,
                    export_id=frame_id,
                    sources={channel: Path(path) for channel, path in paths.items()},
                    status=result["status"],
                    defects=[
                        DefectPrediction.model_validate({"confidence": 1.0, **defect})
                        for defect in result["defects"]
                    ],
                )
                # Frame uploads are temporary, so finish the export before
                # removing them. This IO runs outside the inference lock.
                await run_worker(WorkLane.IO, export_uploaded_frame, export)
            response = {"frame_id": frame_id, "processed_at": processed_at, **result}
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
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
            required, _ = inspection_input_profile()
            validate_inspection_inputs([s], required, req.channels if req else None)
            rows = await run_frame_step(
                inspect_sample, s, req.channels if req else None
            )
        except (OSError, ValueError) as error:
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
        try:
            await run_recording_step(
                storage_service.enqueue_inspection_images, s, result
            )
        except (OSError, ValueError) as error:
            raise HTTPException(422, str(error)) from error
        await run_recording_step(storage_service.enqueue_store, m, s, result)
        baseline = await manual_baseline(m)
        publish_single_inspection(m, result, baseline)
    await compact_completed_jobs()
    return result


def _existing_run(dataset_id: str) -> JobState | None:
    # Multiple tabs may press Run together. One dataset must have only one
    # writer; returning its active job preserves the existing response shape.
    for active in reversed(JOBS.values()):
        if active.dataset_id == dataset_id and active.status in {"queued", "running"}:
            return active
    # Wait for the last accepted frame and its durable checkpoint.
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


@router.post("/inspect/{dataset_id}/run", response_model=JobState)
async def inspect_run(
    dataset_id: str, req: RunInspectionRequest, resume: str | None = None
):
    _require("Operator")
    if resume is None:
        try:
            validate_requested_script(req.script, req.lens_type)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    existing = _existing_run(dataset_id)
    if existing is not None:
        return existing
    if dataset_id in _PREPARING_RESUME:
        raise HTTPException(409, "The saved inspection is already being prepared.")
    check_job_admission()
    manifest = _manifest(dataset_id)
    channels, maximum = req.channels, req.max_samples
    lens_type, script = req.lens_type, req.script
    stored = None
    rows = []
    if resume is not None:
        _PREPARING_RESUME.add(dataset_id)
        try:
            stored, rows = await run_data_io(prepare_resume, dataset_id, resume)
        finally:
            _PREPARING_RESUME.discard(dataset_id)
        channels, maximum = stored.channels, stored.job.total
        lens_type, script = stored.lens_type, stored.script
    try:
        if stored is not None:
            validate_requested_script(script, lens_type)
        required, profile = inspection_input_profile()
        samples = ordered_samples(manifest, maximum)
        if stored is not None and (
            profile != stored.profile
            or len(samples) != stored.job.total
            or any(row["sample_id"] != sample.id for row, sample in zip(rows, samples))
        ):
            raise HTTPException(
                409,
                "Inspection settings or input order changed. Reinspect the dataset.",
            )
        validate_inspection_inputs(samples[len(rows) :], required, channels)
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    # All admission and task ownership changes stay on the main event loop.
    existing = _existing_run(dataset_id)
    if existing is not None:
        return existing
    check_job_admission()
    if stored is not None:
        job = resume_job(stored, rows)
        run = stored
    else:
        job = new_job(dataset_id, len(samples))
        run = BatchRun(
            job=job,
            channels=channels,
            lens_type=lens_type,
            script=script,
            profile=profile,
        )
    start_job(
        job.id,
        channels,
        maximum,
        req.delay_ms if req.delay_ms is not None else settings.default_job_delay_ms,
        run=run,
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
    saved = await run_data_io(load_run, job_id)
    if saved is not None:
        return get_job(job_id)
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


@router.get("/inspection-runs/{dataset_id}")
async def inspection_runs(
    dataset_id: str, limit: int = Query(default=50, ge=1, le=200)
):
    _require("Operator")
    _manifest(dataset_id)
    records = await run_data_io(dataset_runs, dataset_id, limit)
    runs = []
    for index, record in enumerate(records):
        job = JOBS.get(record.job.id, record.job)
        active = job.id in TASKS and not TASKS[job.id].done()
        if not active and job.status in {"queued", "running"}:
            job = job.model_copy(
                update={
                    "status": "failed",
                    "error": "Inspection was interrupted by a service restart.",
                }
            )
        runs.append(
            {
                "id": job.id,
                "kind": record.kind,
                "status": job.status,
                "completed": job.completed,
                "total": job.total,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "summary": job.summary,
                "resumable": index == 0
                and not active
                and job.status == "cancelled"
                and job.finished_at is not None
                and job.completed < job.total,
            }
        )
    return {"items": runs}


@router.get("/inspection-runs/{dataset_id}/{job_id}/results")
async def inspection_run_results(
    dataset_id: str,
    job_id: str,
    limit: int = Query(default=1000, ge=1, le=50000),
    download: bool = False,
):
    _require("Operator")
    record = await run_data_io(load_run, job_id)
    if record is None or record.job.dataset_id != dataset_id:
        raise HTTPException(404, "Unknown inspection run")
    path = run_result_path(job_id)
    if download:
        if record.job.status != "completed" or not path.is_file():
            raise HTTPException(
                409, "Only completed inspection results can be downloaded."
            )
        return FileResponse(
            path,
            media_type="application/x-ndjson",
            filename=f"inspection-{job_id}.jsonl",
        )
    return {"items": await run_data_io(read_result_file, path, limit)}
