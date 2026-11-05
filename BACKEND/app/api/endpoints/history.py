"""History HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import re
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.api.dependencies import _manifest, _require, _sample
from app.core.config import settings
from app.core.data_operations import active_data_operations
from app.core.upload_workers import active_upload_operations
from app.models.history import RingBufferArchiveRequest, SnapshotRequest
from app.services import system_state as state
from app.services.frame_inspection import frame_transaction
from app.services.jobs import JOBS, TASKS, history_cleared
from app.services.storage_service import pending_recordings

router = APIRouter()


@router.post("/actions/snapshot")
def snapshot(req: SnapshotRequest):
    s = _sample(_manifest(req.dataset_id), req.sample_id)
    if req.channel not in s.images:
        raise HTTPException(404, "Channel not found")
    src = Path(s.images[req.channel].absolute_path)
    folder = settings.storage_path / "snapshots" / datetime.now().strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / src.name
    shutil.copy2(src, target)
    state.add_log("info", f"Snapshot saved: {target}")
    return {"saved": str(target)}


@router.post("/history/archive-ring-buffer")
def archive_ring_buffer(req: RingBufferArchiveRequest):
    m = _manifest(req.dataset_id)
    rows = [s for s in m.samples if s.wt_index == req.wt_index]
    root = (
        settings.storage_path
        / "Ringbuffer_Archives"
        / datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    root.mkdir(parents=True, exist_ok=True)
    count = 0
    for s in rows:
        for rec in s.images.values():
            dst = root / rec.relative_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(rec.absolute_path, dst)
            count += 1
    state.add_log("info", f"Archived WT {req.wt_index} ring buffer ({count} images)")
    return {"archive": str(root), "images": count}


@router.delete("/history")
@router.post("/history/clear")
async def clear_history():
    """Clear uploaded datasets and their inspection results, preserving users and settings."""
    _require("Administrator")
    # A manual inspection may be accepting a recording without a batch task.
    # No new admission can race deletion after the queue ownership check.
    async with frame_transaction():
        return _clear_history()


def _clear_history():
    if active_data_operations():
        raise HTTPException(
            409, "Wait for history archive operations to finish before clearing history"
        )
    if active_upload_operations():
        raise HTTPException(
            409, "Wait for the current dataset upload to finish before clearing history"
        )
    active_jobs = [
        job.id for job in JOBS.values() if job.status in {"queued", "running"}
    ]
    if active_jobs:
        raise HTTPException(
            409, "Cannot clear history while an inspection job is running"
        )
    if any(not task.done() for task in TASKS.values()):
        raise HTTPException(
            409,
            "Please wait for the current inspection frame to finish before clearing history",
        )
    if pending_recordings():
        raise HTTPException(
            409,
            "Image storage still owns queued frames. Wait for the background writer "
            "to finish, or correct the storage error shown in System Messages, "
            "before clearing history.",
        )
    folders = ("catalogs", "results", "uploads", "previews")
    removed = {}
    for folder in folders:
        target = settings.storage_path / folder
        if target.exists():
            removed[folder] = sum(1 for path in target.rglob("*") if path.is_file())
            shutil.rmtree(target)
        else:
            removed[folder] = 0
        target.mkdir(parents=True, exist_ok=True)
    state.add_log(
        "warning",
        f"Inspection history cleared by {state.current_session().username}: {removed}",
    )
    history_cleared()
    return {"ok": True, "removed": removed}


@router.get("/actions/archive/{dataset_id}")
def archive(dataset_id: str):
    _require("Operator")
    m = _manifest(dataset_id)
    folder = settings.storage_path / "archives"
    folder.mkdir(parents=True, exist_ok=True)
    label = re.sub(r"[^A-Za-z0-9_-]+", "_", m.name).strip("_")[:80] or "inspection"
    target = (
        folder
        / f"{label}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:12]}.zip"
    )
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for s in m.samples:
            for rec in s.images.values():
                z.write(rec.absolute_path, arcname=rec.relative_path)
        rp = settings.storage_path / "results" / f"{dataset_id}.jsonl"
        if rp.exists():
            z.write(rp, arcname="results.jsonl")
    return FileResponse(target, media_type="application/zip", filename=target.name)
