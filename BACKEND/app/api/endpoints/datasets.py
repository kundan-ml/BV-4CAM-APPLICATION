"""Datasets HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from PIL import UnidentifiedImageError

from app.api.chunk_uploads import create_chunk_upload_router
from app.api.dependencies import _manifest, _normalize_scan_root, _require, _sample
from app.api.upload_route import FolderUploadRoute
from app.core.config import settings
from app.models.datasets import DatasetManifest, LocalPathRequest
from app.services import system_state as state
from app.services.catalog import list_manifests, scan_dataset
from app.services.image_previews import get_image_preview

router = APIRouter()
folder_upload_router = APIRouter(route_class=FolderUploadRoute)
router.include_router(create_chunk_upload_router(_normalize_scan_root))


@router.get("/datasets")
def datasets():
    # Setup images remain addressable by ID for Focus/Registration, but must
    # never consume a tray number or appear in inspection history.
    return [
        m.model_dump(mode="json", exclude={"samples"})
        for m in list_manifests()
        if not _is_setup_dataset(m)
    ]


def _is_setup_dataset(manifest: DatasetManifest) -> bool:
    if manifest.source_type == "setup-upload":
        return True
    return manifest.source_type == "upload" and manifest.name in {
        f"{label} · Camera Head {head}"
        for label in ("Registration", "Focus Check")
        for head in range(1, 5)
    }


@router.get("/datasets/local-folders")
def local_folders(path: str | None = None):
    from app.services.local_folders import list_local_folders

    _require("Operator")
    try:
        return list_local_folders(path)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/datasets/from-path", response_model=DatasetManifest)
def dataset_from_path(req: LocalPathRequest):
    if not settings.allow_arbitrary_local_paths:
        raise HTTPException(403, "Local path loading disabled")
    try:
        m = scan_dataset(Path(req.path), source_type="local-path", name=req.name)
        state.add_log(
            "info", f"Loaded folder dataset {m.name} ({m.sample_count} samples)"
        )
        return m
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@folder_upload_router.post("/datasets/upload-folder", response_model=DatasetManifest)
async def upload_folder(
    files: list[UploadFile] = File(...),
    relative_paths: list[str] = Form(...),
    name: str = Form("uploaded-dataset"),
    purpose: Literal["inspection", "setup"] = Form("inspection"),
):
    if len(files) != len(relative_paths):
        raise HTTPException(400, "files and relative_paths length mismatch")
    root = settings.storage_path / "uploads" / uuid.uuid4().hex[:12]
    root.mkdir(parents=True, exist_ok=True)
    total = 0
    max_bytes = settings.max_upload_mb * 1024 * 1024
    for file, rel in zip(files, relative_paths):
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise HTTPException(400, f"Unsafe path {rel}")
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as dst:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(413, "Upload too large")
                dst.write(chunk)
    source_type = "setup-upload" if purpose == "setup" else "upload"
    m = scan_dataset(_normalize_scan_root(root), source_type=source_type, name=name)
    state.add_log("info", f"Uploaded {purpose} dataset {m.name}")
    return m


router.include_router(folder_upload_router)


@router.post("/datasets/upload-zip", response_model=DatasetManifest)
async def upload_zip(file: UploadFile = File(...), name: str = Form("uploaded-zip")):
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Expected .zip")
    token = uuid.uuid4().hex[:12]
    zpath = settings.storage_path / "uploads" / f"{token}.zip"
    root = settings.storage_path / "uploads" / token
    root.mkdir(parents=True, exist_ok=True)
    with zpath.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    with zipfile.ZipFile(zpath) as zf:
        for member in zf.infolist():
            dest = (root / member.filename).resolve()
            if root.resolve() not in dest.parents and dest != root.resolve():
                raise HTTPException(400, "Unsafe ZIP")
        zf.extractall(root)
    return scan_dataset(_normalize_scan_root(root), source_type="zip-upload", name=name)


@router.get("/datasets/{dataset_id}", response_model=DatasetManifest)
def get_dataset(dataset_id: str):
    return _manifest(dataset_id)


@router.get("/datasets/{dataset_id}/samples")
def samples(
    dataset_id: str, offset: int = 0, limit: int = 500, category: str | None = None
):
    m = _manifest(dataset_id)
    rows = m.samples
    if category:
        rows = [x for x in rows if x.category == category]
    return {
        "total": len(rows),
        "items": [x.model_dump(mode="json") for x in rows[offset : offset + limit]],
    }


@router.get("/datasets/{dataset_id}/image/{sample_id}/{channel}")
def original_image(dataset_id: str, sample_id: str, channel: str):
    s = _sample(_manifest(dataset_id), sample_id)
    if channel not in s.images:
        raise HTTPException(404, "Channel not found")
    rec = s.images[channel]
    suffix = Path(rec.absolute_path).suffix.lower()
    media_type = "image/tiff" if suffix in {".tif", ".tiff"} else "image/bmp"
    return FileResponse(rec.absolute_path, media_type=media_type, filename=rec.filename)


@router.get("/datasets/{dataset_id}/preview/{sample_id}/{channel}.png")
def preview(
    dataset_id: str,
    sample_id: str,
    channel: str,
    width: int = Query(
        default=0,
        ge=0,
        le=1024,
        description="Maximum thumbnail side in pixels; 0 keeps original resolution",
    ),
    format: Literal["png", "webp"] = Query(
        default="png", description="PNG full preview or lightweight WebP thumbnail"
    ),
):
    try:
        target = get_image_preview(
            dataset_id, sample_id, channel, width=width, image_format=format
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except UnidentifiedImageError as exc:
        raise HTTPException(415, "The source image cannot be decoded") from exc
    return FileResponse(
        target,
        media_type=f"image/{format}",
        headers={"Cache-Control": "private, max-age=0, must-revalidate"},
    )
