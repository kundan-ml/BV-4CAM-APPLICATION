from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import HTTPException

from app.core.config import settings
from app.core.data_operations import run_data_io
from app.core.workers import WorkLane, run_worker
from app.models.datasets import DatasetManifest, SampleRecord
from app.models.inspection import (
    ChannelInspection,
    DefectPrediction,
    JobState,
    SampleInspection,
)
from app.persistence.inspection_runs import (
    BatchRun,
    dataset_runs,
    load_run,
    run_result_path,
    save_run,
)
from app.persistence.job_archive import archive_jobs, archived_baseline, archived_job
from app.persistence.results import (
    append_result,
    read_result_file,
    read_results,
    replace_result_file,
    result_path,
)
from app.services.catalog import load_manifest, manifest_path
from app.services.frame_inspection import (
    frame_transaction,
    run_frame_step,
    run_recording_step,
)
from app.services.halcon_adapter import inspect_sample
from app.services.storage_service import enqueue_inspection_images, enqueue_store
from app.services.system_state import add_log

JOBS: dict[str, JobState] = {}
SUBSCRIBERS: dict[str, set[asyncio.Queue]] = defaultdict(set)
TASKS: dict[str, asyncio.Task] = {}

# Shared viewers subscribe to the inspection system, not the tab that started
# a job. All registry/snapshot operations run on the application's event loop.
LIVE_SUBSCRIBERS: set[asyncio.Queue] = set()
LIVE_STREAM_ID = uuid.uuid4().hex
LIVE_SEQUENCE = 0
JOB_RESULTS: dict[str, list[dict]] = {}
_INSPECTION_DATASETS: dict[str, tuple[int, bool]] = {}
_CACHE_ERROR: str | None = None
_COMPACTING = False


def _archive_manual_jobs(records: list[tuple[JobState, list[dict]]]) -> None:
    archive_jobs([(job, rows) for job, rows in records if load_run(job.id) is None])


def _overflow_jobs() -> list[str]:
    # Preserve the newest visible terminal snapshot even while another dataset
    # is running; slow clients must still be able to resync without lost rows.
    terminal = [job for job in JOBS.values() if job.status not in {"queued", "running"}]
    pinned = next((job.id for job in reversed(terminal) if _is_visible_job(job)), None)
    entries = len(terminal)
    rows = sum(len(JOB_RESULTS.get(job.id, [])) for job in terminal)
    candidates = []
    for job in terminal:
        if (
            entries <= settings.completed_job_cache_entries
            and rows <= settings.completed_job_cache_rows
        ):
            break
        task = TASKS.get(job.id)
        if job.id == pinned or (task is not None and not task.done()):
            continue
        if SUBSCRIBERS.get(job.id):
            continue
        candidates.append(job.id)
        entries -= 1
        rows -= len(JOB_RESULTS.get(job.id, []))
    return candidates


def check_job_admission() -> None:
    from app.core.camera_operations import camera_inspection_active

    if camera_inspection_active():
        raise HTTPException(
            409,
            "Stop automatic inspection or wait for the current camera test to finish",
        )
    if _CACHE_ERROR and _overflow_jobs():
        raise HTTPException(
            503,
            "Job archive is unavailable; correct storage before starting another inspection",
        )
    active = {
        job.id for job in JOBS.values() if job.status in {"queued", "running"}
    } | {job_id for job_id, task in TASKS.items() if not task.done()}
    if len(active) >= settings.max_active_inspection_jobs:
        raise HTTPException(
            429, "Inspection queue is full; wait for an active job to finish"
        )


async def compact_completed_jobs() -> None:
    """Freeze terminal records, archive off-loop, then recheck before eviction."""
    global _CACHE_ERROR, _COMPACTING
    if _COMPACTING:
        return
    identifiers = _overflow_jobs()
    if not identifiers:
        return
    records = [
        (JOBS[key].model_copy(deep=True), JOB_RESULTS.get(key, []))
        for key in identifiers
    ]
    _COMPACTING = True
    try:
        await run_data_io(_archive_manual_jobs, records)
    except Exception as error:
        _CACHE_ERROR = str(error)
        logging.getLogger(__name__).exception("Could not archive completed jobs")
        # Keep the committed results. Admission backpressure prevents repeated
        # completed runs growing memory indefinitely on a failed storage drive.
        return
    finally:
        _COMPACTING = False
    _CACHE_ERROR = None
    still_eligible = set(_overflow_jobs())
    for archived, rows in records:
        current = JOBS.get(archived.id)
        if (
            current is not None
            and current == archived
            and archived.id in still_eligible
        ):
            JOBS.pop(archived.id, None)
            JOB_RESULTS.pop(archived.id, None)
    datasets = {job.dataset_id for job in JOBS.values()}
    for dataset_id in list(_INSPECTION_DATASETS):
        if dataset_id not in datasets:
            _INSPECTION_DATASETS.pop(dataset_id, None)


def get_job(job_id: str) -> JobState | None:
    if job_id in JOBS:
        return JOBS[job_id]
    run = load_run(job_id)
    if run is None:
        return archived_job(job_id)
    if run.job.status in {"queued", "running"}:
        run.job.status = "failed"
        run.job.error = "Inspection was interrupted by a service restart."
    return run.job


def job_cache_status() -> dict:
    return {
        "jobs_in_memory": len(JOBS),
        "cached_result_rows": sum(len(rows) for rows in tuple(JOB_RESULTS.values())),
        "completed_entry_limit": settings.completed_job_cache_entries,
        "completed_row_limit": settings.completed_job_cache_rows,
        "active_job_limit": settings.max_active_inspection_jobs,
        "archive_error": _CACHE_ERROR,
    }


def _is_visible_job(job: JobState) -> bool:
    path = manifest_path(job.dataset_id)
    try:
        modified = path.stat().st_mtime_ns
        cached = _INSPECTION_DATASETS.get(job.dataset_id)
        if cached is not None and cached[0] == modified:
            return cached[1]
        manifest = load_manifest(job.dataset_id)
    except (FileNotFoundError, ValueError):
        return False
    setup_names = {
        f"{label} · Camera Head {head}"
        for label in ("Registration", "Focus Check")
        for head in range(1, 5)
    }
    visible = manifest.source_type != "setup-upload" and not (
        manifest.source_type == "upload" and manifest.name in setup_names
    )
    # Setup uploads do not enter JOBS, so ordinary completed-job compaction
    # alone cannot reclaim their visibility entries during repeated Focus use.
    if job.dataset_id not in _INSPECTION_DATASETS and len(_INSPECTION_DATASETS) >= 256:
        _INSPECTION_DATASETS.pop(next(iter(_INSPECTION_DATASETS)))
    _INSPECTION_DATASETS[job.dataset_id] = (modified, visible)
    return visible


def current_inspection_job() -> JobState | None:
    """The newest active inspection takes precedence over finished jobs."""
    ordered = list(reversed(JOBS.values()))
    for active_only in (True, False):
        for job in ordered:
            if active_only and job.status not in {"queued", "running"}:
                continue
            if _is_visible_job(job):
                return job
    return None


def live_snapshot(
    after_sequence: int | None = None, stream_id: str | None = None
) -> dict:
    """An atomic, committed view; never includes a previous run's results."""
    job = current_inspection_job()
    if stream_id == LIVE_STREAM_ID and after_sequence == LIVE_SEQUENCE:
        return {
            "type": "heartbeat",
            "stream_id": LIVE_STREAM_ID,
            "sequence": LIVE_SEQUENCE,
            "current_job_id": job.id if job else None,
        }
    rows = []
    if job is not None and job.completed:
        # The cache is updated only with the result event, after storage has
        # finished, so job progress and results always describe the same frame.
        rows = list(JOB_RESULTS.get(job.id, []))
    return {
        "type": "snapshot",
        "stream_id": LIVE_STREAM_ID,
        "sequence": LIVE_SEQUENCE,
        "current_job_id": job.id if job else None,
        "job": job.model_dump(mode="json") if job else None,
        "results": rows,
    }


def _publish_live(payload: dict) -> None:
    global LIVE_SEQUENCE
    LIVE_SEQUENCE += 1
    current = current_inspection_job()
    event = {
        **payload,
        "stream_id": LIVE_STREAM_ID,
        "sequence": LIVE_SEQUENCE,
        "current_job_id": current.id if current else None,
    }
    for queue in tuple(LIVE_SUBSCRIBERS):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            # Never silently discard an inspection frame. Slow viewers get a
            # new authoritative snapshot instead of a partial/outdated tray.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(
                {
                    "type": "resync",
                    "stream_id": LIVE_STREAM_ID,
                    "sequence": LIVE_SEQUENCE,
                }
            )


def history_cleared() -> None:
    global _CACHE_ERROR
    _CACHE_ERROR = None
    JOBS.clear()
    JOB_RESULTS.clear()
    _INSPECTION_DATASETS.clear()
    _publish_live({"type": "snapshot", "job": None, "results": []})


def _cached_manual_baseline(manifest: DatasetManifest) -> list[dict] | None:
    for previous in reversed(JOBS.values()):
        if (
            previous.dataset_id == manifest.id
            and previous.id in JOB_RESULTS
            and _is_visible_job(previous)
        ):
            return JOB_RESULTS[previous.id]
    return None


def _persisted_manual_baseline(manifest: DatasetManifest) -> list[dict]:
    archived = archived_baseline(manifest.id)
    limit = max(len(manifest.samples), 1)
    runs = dataset_runs(manifest.id, limit=1)
    if runs:
        latest = runs[0].job
        if latest.status in {"completed", "cancelled"} and latest.completed:
            path = run_result_path(latest.id)
            last = read_result_file(path, limit=1)
            if last and (
                not archived
                or last[-1].get("created_at", "") > archived[-1].get("created_at", "")
            ):
                return read_result_file(path, limit=limit)
    return archived if archived is not None else get_results(manifest.id, limit=limit)


async def manual_baseline(manifest: DatasetManifest) -> list[dict]:
    """Read evicted baselines off-loop while the manual frame barrier is held."""
    cached = _cached_manual_baseline(manifest)
    if cached is not None:
        return cached
    return await run_worker(WorkLane.IO, _persisted_manual_baseline, manifest)


def publish_single_inspection(
    manifest: DatasetManifest,
    result: SampleInspection,
    baseline: list[dict] | None = None,
) -> None:
    """Share an idle manual completion without rewriting batch result files."""
    # A standalone frame must not supersede an active production tray, nor
    # take authority while a cancelled frame is still completing in HALCON.
    for existing in JOBS.values():
        if existing.status in {"queued", "running"} and _is_visible_job(existing):
            return
    for job_id, task in TASKS.items():
        existing = JOBS.get(job_id)
        if existing is not None and not task.done() and _is_visible_job(existing):
            return

    now = datetime.now(timezone.utc)
    job = JobState(
        id=uuid.uuid4().hex[:12],
        dataset_id=manifest.id,
        status="completed",
        total=len(manifest.samples),
        completed=0,
        started_at=now,
        finished_at=now,
    )
    if not _is_visible_job(job):
        return
    cached = _cached_manual_baseline(manifest)
    if cached is not None:
        baseline = cached
    if baseline is None:
        baseline = _persisted_manual_baseline(manifest)
    # Preserve prior results but replace repeated inspection of the same lens.
    # Appending the new completion makes the final row the current live frame.
    merged_by_id = {
        row["sample_id"]: row
        for row in baseline
        if row["sample_id"] != result.sample_id
    }
    merged = [*merged_by_id.values(), result.model_dump(mode="json")]
    job.completed = len(merged)
    counts = {
        status: sum(row["status"] == status for row in merged)
        for status in ("OK", "NOK", "WARN")
    }
    job.summary = {
        **counts,
        "yield": round(counts["OK"] / max(job.completed, 1) * 100, 2),
    }
    JOBS[job.id] = job
    JOB_RESULTS[job.id] = merged
    _publish_live(live_snapshot())


async def publish(job_id: str, payload: dict):
    for q in list(SUBSCRIBERS.get(job_id, set())):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass
    if _is_visible_job(JOBS[job_id]):
        _publish_live(payload)


def new_job(dataset_id: str, total: int) -> JobState:
    job = JobState(
        id=uuid.uuid4().hex[:12],
        dataset_id=dataset_id,
        status="queued",
        total=total,
        completed=0,
        started_at=datetime.now(timezone.utc),
    )
    job.results_path = str(run_result_path(job.id))
    _register_run(job, [])
    return job


def _register_run(job: JobState, rows: list[dict]) -> None:
    # Reinsert so a resumed run takes precedence over previously selected views.
    JOBS.pop(job.id, None)
    JOBS[job.id] = job
    JOB_RESULTS[job.id] = rows
    if _is_visible_job(job):
        _publish_live(
            live_snapshot()
            if rows
            else {"type": "started", "job": job.model_dump(mode="json")}
        )


def _preserve_legacy_results(dataset_id: str) -> None:
    source = result_path(dataset_id)
    if not source.is_file() or dataset_runs(dataset_id, limit=1):
        return
    rows = read_results(dataset_id, limit=0)
    if not rows:
        return
    job_id = uuid.uuid4().hex[:12]
    destination = run_result_path(job_id)
    replace_result_file(source, destination)
    save_run(
        BatchRun(
            kind="legacy",
            job=JobState(
                id=job_id,
                dataset_id=dataset_id,
                status="completed",
                total=len(rows),
                completed=len(rows),
                started_at=datetime.fromisoformat(rows[0]["created_at"]),
                finished_at=datetime.fromisoformat(rows[-1]["created_at"]),
                summary=_summarize(rows),
                results_path=str(destination),
            ),
        )
    )


def _summarize(rows: list[dict]) -> dict:
    totals = dict.fromkeys(("OK", "NOK", "WARN"), 0)
    for row in rows:
        totals[row["status"]] += 1
    return {**totals, "yield": round(totals["OK"] / max(len(rows), 1) * 100, 2)}


def prepare_resume(dataset_id: str, job_id: str) -> tuple[BatchRun, list[dict]]:
    stored = dataset_runs(dataset_id, limit=1)
    run = stored[0] if stored else None
    if (
        run is None
        or run.job.id != job_id
        or run.job.status != "cancelled"
        or run.job.finished_at is None
        or run.job.completed >= run.job.total
    ):
        raise HTTPException(409, "Only the latest stopped inspection can be resumed.")
    rows = read_result_file(run_result_path(job_id), limit=0)
    if len(rows) != run.job.completed:
        raise HTTPException(409, "Saved progress is incomplete. Reinspect the dataset.")
    return run, rows


def resume_job(run: BatchRun, rows: list[dict]) -> JobState:
    job = run.job
    job.status = "queued"
    job.finished_at = None
    job.current_sample_id = None
    job.results_path = str(run_result_path(job.id))
    _register_run(job, rows)
    return job


def _inspection_error_rows(
    sample: SampleRecord, channels: list[str] | None, exc: Exception, elapsed_ms: float
) -> list[ChannelInspection]:
    """Represent a failed lens without inventing a successful HALCON result."""
    requested = {channel.lower() for channel in channels} if channels else None
    selected = [
        channel
        for channel in ("h", "d", "n", "p")
        if requested is None or channel in requested
    ] or ["h", "d", "n", "p"]
    error = DefectPrediction(
        name="Inspection error (TEST_ERROR)", confidence=1.0, severity="critical"
    )
    message = f"{type(exc).__name__}: {exc}"
    return [
        ChannelInspection(
            channel=channel,
            image_path=sample.images[channel].absolute_path
            if channel in sample.images
            else "",
            status="WARN",
            defects=[error] if index == 0 else [],
            engine="inspection-error",
            elapsed_ms=round(elapsed_ms, 3),
            measurements={"error_code": "TEST_ERROR", "inspection_error": message},
        )
        for index, channel in enumerate(selected)
    ]


async def run_job(
    job_id: str,
    channels: list[str] | None,
    max_samples: int | None,
    delay_ms: int,
    *,
    run: BatchRun | None = None,
):
    job = JOBS[job_id]
    run_path = run_result_path(job_id)
    run = run or BatchRun(job=job, channels=channels)
    counts = _summarize(JOB_RESULTS[job_id])
    ok, nok, warn = counts["OK"], counts["NOK"], counts["WARN"]
    timings = {
        "inference": 0.0,
        "result_write": 0.0,
        "storage_statistics": 0.0,
        "dispatch": 0.0,
    }
    measured = 0
    try:
        manifest = load_manifest(job.dataset_id)
        samples = ordered_samples(manifest, max_samples)
        job.total = len(samples)
        if job.status != "cancelled":
            job.status = "running"
        add_log("info", f"Inspection job {job.id} started for {manifest.name}")
        await run_recording_step(_preserve_legacy_results, job.dataset_id)
        await run_recording_step(save_run, run)
        for sample in samples[job.completed :]:
            if job.status == "cancelled":
                break
            # One lens transaction: all four illuminations -> HALCON ->
            # commit result/enqueue export -> publish. Image pixels are saved
            # independently; frame/result ordering stays atomic for all clients.
            async with frame_transaction():
                if job.status == "cancelled":
                    break
                job.current_sample_id = sample.id
                await publish(
                    job_id, {"type": "progress", "job": job.model_dump(mode="json")}
                )
                started = time.perf_counter()
                inspection_failed = False
                try:
                    channel_results = await run_frame_step(
                        inspect_sample, sample, channels
                    )
                except Exception as exc:
                    # Only input/HALCON failures belong to a single lens. The
                    # result write, storage and publication below must still
                    # succeed before another lens may enter this transaction.
                    if asyncio.current_task().cancelling():
                        raise asyncio.CancelledError() from exc
                    inspection_failed = True
                    channel_results = _inspection_error_rows(
                        sample, channels, exc, (time.perf_counter() - started) * 1000
                    )
                    add_log(
                        "error",
                        f"Inspection job {job.id}, sample {sample.id}: {type(exc).__name__}: {exc}. Marked as inspection error; continuing with the next lens.",
                    )
                timings["inference"] += (time.perf_counter() - started) * 1000
                statuses = {r.status for r in channel_results}
                status = (
                    "NOK"
                    if "NOK" in statuses
                    else "WARN"
                    if "WARN" in statuses
                    else "OK"
                )
                defects = [d for r in channel_results for d in r.defects]
                result = SampleInspection(
                    dataset_id=manifest.id,
                    sample_id=sample.id,
                    position=sample.position,
                    wt_index=sample.wt_index,
                    category=sample.category,
                    status=status,
                    expected_label=sample.metadata.defect_label,
                    channels=channel_results,
                    defects=defects,
                    created_at=datetime.now(timezone.utc),
                )
                if not inspection_failed:
                    await run_recording_step(
                        enqueue_inspection_images,
                        sample,
                        result,
                        job.started_at,
                        job.id,
                    )
                started = time.perf_counter()
                await run_recording_step(append_result, run_path, result)
                timings["result_write"] += (time.perf_counter() - started) * 1000
                started = time.perf_counter()
                if inspection_failed:
                    # A missing/corrupt input cannot be decoded for image
                    # optimization. Keep its JSON result and statistics, and
                    # retain the source files for diagnosis.
                    await run_recording_step(
                        enqueue_store, manifest, sample, result, skip_images=True
                    )
                else:
                    await run_recording_step(enqueue_store, manifest, sample, result)
                timings["storage_statistics"] += (time.perf_counter() - started) * 1000
                if status == "OK":
                    ok += 1
                elif status == "NOK":
                    nok += 1
                else:
                    warn += 1
                job.completed += 1
                job.summary = {
                    "OK": ok,
                    "NOK": nok,
                    "WARN": warn,
                    "yield": round(ok / max(job.completed, 1) * 100, 2),
                }
                result_payload = result.model_dump(mode="json")
                JOB_RESULTS[job_id].append(result_payload)
                started = time.perf_counter()
                await publish(
                    job_id,
                    {
                        "type": "result",
                        "result": result_payload,
                        "job": job.model_dump(mode="json"),
                    },
                )
                timings["dispatch"] += (time.perf_counter() - started) * 1000
                measured += 1
            if delay_ms:
                await asyncio.sleep(delay_ms / 1000)
        if job.status != "cancelled" or job.completed == job.total:
            await run_recording_step(
                replace_result_file, run_path, result_path(manifest.id)
            )
            job.status = "completed"
        job.finished_at = datetime.now(timezone.utc)
        job.results_path = str(run_path)
        job.current_sample_id = None
        await run_recording_step(save_run, run)
        if measured:
            add_log(
                "info",
                f"Job {job.id} measured average ms/lens: "
                + ", ".join(
                    f"{name}={value / measured:.3f}" for name, value in timings.items()
                )
                + f", configured pacing={delay_ms} ms",
            )
        add_log("info", f"Inspection job {job.id} {job.status}: {job.summary}")
        await publish(job_id, {"type": job.status, "job": job.model_dump(mode="json")})
    except Exception as exc:
        job.status = "failed"
        job.error = repr(exc)
        job.finished_at = datetime.now(timezone.utc)
        job.current_sample_id = None
        try:
            await run_recording_step(save_run, run)
        except Exception:
            logging.getLogger(__name__).exception(
                "Could not save failed inspection run"
            )
        add_log("error", f"Job {job.id} failed: {exc}")
        await publish(job_id, {"type": "failed", "job": job.model_dump(mode="json")})
    await compact_completed_jobs()


def ordered_samples(manifest: DatasetManifest, limit: int | None) -> list[SampleRecord]:
    return sorted(
        manifest.samples, key=lambda sample: (sample.wt_index, sample.position)
    )[:limit]


def start_job(
    job_id: str,
    channels: list[str] | None,
    max_samples: int | None,
    delay_ms: int,
    *,
    run: BatchRun | None = None,
):
    task = asyncio.create_task(
        run_job(job_id, channels, max_samples, delay_ms, run=run)
    )
    TASKS[job_id] = task
    task.add_done_callback(lambda _: TASKS.pop(job_id, None))


def cancel_job(job_id: str):
    job = JOBS[job_id]
    if job.status in {"queued", "running"}:
        job.status = "cancelled"
    return job


async def stop_jobs() -> None:
    """Drain accepted native/file operations before shutting down executors."""
    tasks = list(TASKS.items())
    for job_id, task in tasks:
        if job_id in JOBS and JOBS[job_id].status in {"queued", "running"}:
            JOBS[job_id].status = "cancelled"
        task.cancel()
    if tasks:
        await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)


def get_results(dataset_id: str, limit: int = 1000) -> list[dict]:
    path = result_path(dataset_id)
    if path.is_file():
        return read_results(dataset_id, limit)
    runs = dataset_runs(dataset_id, limit=1)
    return read_result_file(run_result_path(runs[0].job.id), limit) if runs else []
