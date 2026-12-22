"""Bounded folder uploads through Vercel/Cloudflare, published only at finish.

Existing multipart uploads remain unchanged. Raw chunks never use multipart
temporary files; files are staged on the configured backend storage drive.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.dependencies import _require
from app.core.config import settings
from app.core.storage_budget import ensure_storage_space
from app.core.upload_workers import run_upload
from app.services.catalog import (
    DatasetInputError,
    list_manifest_summaries,
    load_manifest,
    scan_dataset,
)

CHUNK_BYTES = 2 * 1024 * 1024
_LOCKS = [asyncio.Lock() for _ in range(128)]


class BeginUpload(BaseModel):
    name: str = Field(default="Inspection lot", min_length=1, max_length=200)
    purpose: Literal["inspection", "setup"] = "inspection"
    file_count: int = Field(ge=1)
    total_bytes: int = Field(ge=1)
    include_samples: bool = False


def _session(upload_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        raise HTTPException(404, "Unknown upload session")
    return settings.storage_path / "uploads" / ".chunk-sessions" / upload_id


def _read(folder: Path) -> dict:
    try:
        return json.loads((folder / "session.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HTTPException(
            404, "Upload session no longer exists; select the folder again"
        ) from None


def _save(folder: Path, state: dict) -> None:
    temporary = folder / "session.tmp"
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(folder / "session.json")


def _relative(raw: str, *, setup: bool = False) -> str:
    # Portable paths: Windows drive/ADS syntax and case-insensitive collisions
    # must not write outside the private stage or overwrite another camera file.
    normalized = raw.replace("\\", "/")
    parts = normalized.split("/")
    if len(normalized) > 2048 or any(
        not part
        or part in {".", ".."}
        or any(ord(char) < 32 for char in part)
        or any(char in part for char in ':<>"|?*')
        or part.endswith((".", " "))
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
        for part in parts
    ):
        raise HTTPException(400, "Unsafe image path")
    suffixes = {".bmp", ".tif", ".tiff", ".png"} if setup else {".bmp", ".tif", ".tiff"}
    if PurePosixPath(normalized).suffix.lower() not in suffixes:
        raise HTTPException(400, "Only BMP, TIF, and TIFF images are supported")
    return normalized


async def _body(request: Request) -> bytes:
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > CHUNK_BYTES:
        raise HTTPException(413, "Upload chunk too large; maximum is 2 MiB")
    payload = bytearray()
    async for block in request.stream():
        if len(payload) + len(block) > CHUNK_BYTES:
            raise HTTPException(413, "Upload chunk too large; maximum is 2 MiB")
        payload.extend(block)
    if not payload:
        raise HTTPException(400, "Empty image chunk")
    return bytes(payload)


def create_chunk_upload_router(normalize_root: Callable[[Path], Path]) -> APIRouter:
    def require_operator() -> None:
        _require("Operator")

    router = APIRouter(
        prefix="/datasets/uploads",
        tags=["dataset uploads"],
        dependencies=[Depends(require_operator)],
    )

    def response(manifest, state: dict) -> dict:
        return manifest.model_dump(
            mode="json", exclude=set() if state["include_samples"] else {"samples"}
        )

    def published(state: dict, destination: Path):
        if state.get("dataset_id"):
            try:
                return load_manifest(state["dataset_id"])
            except FileNotFoundError:
                raise HTTPException(
                    410, "This completed dataset has been removed"
                ) from None
        # Recover a finish interrupted after catalog publication, before the
        # acknowledgement was saved. Never create a second lot on a retry.
        if destination.is_dir():
            source = str(normalize_root(destination).resolve())
            return next(
                (
                    load_manifest(summary["id"])
                    for summary in list_manifest_summaries()
                    if summary["source_path"] == source
                ),
                None,
            )
        return None

    def begin_upload(payload: BeginUpload):
        ensure_storage_space(settings.storage_path)
        if payload.file_count > settings.max_upload_files:
            raise HTTPException(
                413, f"Too many images; maximum is {settings.max_upload_files}"
            )
        if payload.total_bytes > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(
                413, f"Folder exceeds the backend limit of {settings.max_upload_mb} MB"
            )
        # Large setup/BV folders only need a summary. Four-camera setup uploads
        # can keep their existing samples response without a huge Vercel body.
        if payload.include_samples and payload.file_count > 4:
            raise HTTPException(
                400, "Sample details are only included for four-image setup uploads"
            )
        upload_id = uuid.uuid4().hex
        folder = _session(upload_id)
        (folder / "images").mkdir(parents=True)
        _save(folder, {**payload.model_dump(), "files": {}, "dataset_id": None})
        return {"upload_id": upload_id, "chunk_bytes": CHUNK_BYTES}

    @router.post("")
    async def begin(payload: BeginUpload):
        return await run_upload(begin_upload, payload)

    @router.put("/{upload_id}/files/{index}")
    async def chunk(
        upload_id: str,
        index: int,
        request: Request,
        path: str = Query(min_length=1, max_length=2048),
        size: int = Query(gt=0),
        offset: int = Query(ge=0),
    ):
        folder = _session(upload_id)
        state = await run_upload(_read, folder)
        relative = _relative(path, setup=state["purpose"] == "setup")
        body = await _body(request)
        async with _LOCKS[int(upload_id[:8], 16) % len(_LOCKS)]:
            return await run_upload(
                write_chunk, folder, index, relative, size, offset, body
            )

    def write_chunk(
        folder: Path, index: int, relative: str, size: int, offset: int, body: bytes
    ):
        state = _read(folder)  # History may have been cleared during transfer.
        if state.get("dataset_id"):
            raise HTTPException(409, "Upload already completed")
        if (
            not 0 <= index < state["file_count"]
            or size > state["total_bytes"]
            or offset + len(body) > size
        ):
            raise HTTPException(400, "Invalid file index, size, or chunk range")
        key = str(index)
        row = state["files"].get(key)
        if row is None:
            if offset:
                raise HTTPException(409, "The first chunk must start at offset zero")
            if any(
                entry["path"].casefold() == relative.casefold()
                for entry in state["files"].values()
            ):
                raise HTTPException(400, "Duplicate image path")
            if any(
                entry["path"].casefold().startswith(relative.casefold() + "/")
                or relative.casefold().startswith(entry["path"].casefold() + "/")
                for entry in state["files"].values()
            ):
                raise HTTPException(400, "An image path conflicts with a folder path")
            if (
                sum(entry["size"] for entry in state["files"].values()) + size
                > state["total_bytes"]
            ):
                raise HTTPException(413, "Declared file sizes exceed the folder size")
            row = {"path": relative, "size": size, "received": 0}
        if row["path"] != relative or row["size"] != size:
            raise HTTPException(409, "Image metadata changed during upload")
        target = folder / "images" / relative
        received = row["received"]
        if offset < received:
            with target.open("rb") as existing:
                existing.seek(offset)
                duplicate = existing.read(len(body))
            if offset + len(body) <= received and duplicate == body:
                return {"next_offset": offset + len(body)}
            raise HTTPException(409, "Conflicting retried chunk")
        if offset != received:
            raise HTTPException(409, f"Expected chunk offset {received}")
        target.parent.mkdir(parents=True, exist_ok=True)
        ensure_storage_space(folder, len(body))
        # Drain in-flight writes before releasing the session's async lock.
        # A retry truncates only unacknowledged bytes in this private stage.
        with target.open("r+b" if target.exists() else "w+b") as output:
            output.truncate(received)
            output.seek(received)
            output.write(body)
        row["received"] += len(body)
        state["files"][key] = row
        _save(folder, state)
        return {"next_offset": row["received"]}

    @router.post("/{upload_id}/finish")
    async def finish(upload_id: str):
        folder = _session(upload_id)
        async with _LOCKS[int(upload_id[:8], 16) % len(_LOCKS)]:
            return await run_upload(finish_upload, folder, upload_id)

    def finish_upload(folder: Path, upload_id: str):
        state = _read(folder)
        destination = settings.storage_path / "uploads" / upload_id
        manifest = published(state, destination)
        if manifest is not None:
            state["dataset_id"] = manifest.id
            _save(folder, state)
            return response(manifest, state)
        rows = list(state["files"].values())
        if (
            len(rows) != state["file_count"]
            or any(row["received"] != row["size"] for row in rows)
            or sum(row["size"] for row in rows) != state["total_bytes"]
        ):
            raise HTTPException(409, "Folder upload is incomplete")
        if not destination.exists():
            (folder / "images").replace(destination)
        try:
            manifest = scan_dataset(
                normalize_root(destination),
                source_type="setup-upload" if state["purpose"] == "setup" else "upload",
                name=state["name"],
            )
        except DatasetInputError as exc:
            raise HTTPException(422, str(exc)) from exc
        state["dataset_id"] = manifest.id
        _save(folder, state)
        from app.services.system_state import add_log

        add_log(
            "info", f"Uploaded {state['purpose']} dataset {manifest.name} (chunked)"
        )
        return response(manifest, state)

    @router.delete("/{upload_id}")
    async def abort(upload_id: str):
        folder = _session(upload_id)
        async with _LOCKS[int(upload_id[:8], 16) % len(_LOCKS)]:
            return await run_upload(abort_upload, folder, upload_id)

    def abort_upload(folder: Path, upload_id: str):
        if not folder.exists():
            return {"ok": True}
        state = _read(folder)
        destination = settings.storage_path / "uploads" / upload_id
        if published(state, destination) is not None:
            # A lost finish response must never make client cleanup delete
            # a dataset that other users can already inspect.
            return {"ok": True, "published": True}
        if destination.exists():
            shutil.rmtree(destination)
        shutil.rmtree(folder)
        return {"ok": True}

    return router
