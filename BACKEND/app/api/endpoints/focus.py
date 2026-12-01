"""Focus checks for saved images and live cameras."""

from __future__ import annotations

import uuid
import zipfile
from contextlib import ExitStack
from datetime import datetime
from io import BytesIO
from pathlib import PurePosixPath

from fastapi import APIRouter, File, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse

from app.api.dependencies import (
    _channel_name,
    _manifest,
    _require,
    _require_setup,
    _sample,
)
from app.api.endpoints.hardware import call_camera, require_idle
from app.core.camera_operations import camera_inspection
from app.core.config import settings
from app.core.upload_workers import run_upload
from app.core.workers import WorkLane, run_worker
from app.models.datasets import DatasetManifest
from app.models.focus import FocusCheckRequest, FocusConfig, LiveFocusRequest
from app.services import system_state as state
from app.services.dataset_uploads import import_folder
from app.services.focus_checks import (
    configuration_payload as focus_configuration_payload,
)
from app.services.focus_checks import (
    evaluate as evaluate_focus,
)
from app.services.focus_checks import (
    validate_config as validate_focus_config,
)
from app.services.output_storage import output_folder

router = APIRouter()


@router.get("/setup/focus/cameras")
async def focus_cameras():
    _require("Operator")
    inventory = await call_camera("snapshot")
    return {
        "config": {"cameras": inventory["config"]["cameras"]},
        "connected": inventory["connected"],
    }


def _evaluate_live_frames(frames, tab, config, role):
    return [
        evaluate_focus(BytesIO(image.png), frame.channel, tab, config, role)
        for frame, image in frames
    ]


@router.post("/setup/focus/live/{head}")
async def focus_live(req: LiveFocusRequest, head: int = Path(ge=1, le=4)):
    _require("Operator")
    _require_setup()
    require_idle()
    with camera_inspection():
        frames = await call_camera("capture_focus", head, req.camera_id, req.timeout_ms)
        try:
            results = await run_worker(
                WorkLane.ANALYSIS,
                _evaluate_live_frames,
                frames,
                req.tab,
                state.FOCUS_CONFIG,
                state.current_session().role,
            )
        except (ValueError, OSError) as error:
            raise HTTPException(422, str(error)) from error
    return {"frames": [frame for frame, _ in frames], "results": results}


def _import_lens_snapshot(source, head: int) -> DatasetManifest:
    root = settings.storage_path / "uploads" / uuid.uuid4().hex[:12]
    try:
        with zipfile.ZipFile(source) as archive, ExitStack() as stack:
            members = [member for member in archive.infolist() if not member.is_dir()]
            if not 1 <= len(members) <= 4:
                raise HTTPException(
                    422, "Select a one-lens snapshot ZIP with up to four images"
                )
            if (
                sum(member.file_size for member in members)
                > settings.max_frame_mb * 1024**2
            ):
                raise HTTPException(413, "Expanded snapshot exceeds the upload limit")
            files = []
            seen = set()
            for member in members:
                path = PurePosixPath(member.filename)
                suffix = path.suffix.lower()
                if len(path.parts) != 2 or suffix not in {
                    ".bmp",
                    ".png",
                    ".tif",
                    ".tiff",
                }:
                    raise HTTPException(
                        422, "Snapshot images must use h, d, n or p folders"
                    )
                channel = path.parts[0]
                if channel not in {"h", "d", "n", "p"} or channel in seen:
                    raise HTTPException(
                        422, "The snapshot must have one image per illumination"
                    )
                seen.add(channel)
                camera = {"h": 1, "d": 2, "n": 3, "p": 4}[channel]
                tag = f"#{camera}" if suffix in {".tif", ".tiff"} else f".{channel}"
                original = stack.enter_context(archive.open(member))
                files.append((original, f"LensSnapshot{tag}{suffix}"))
            return import_folder(
                files,
                root,
                lambda value: value,
                f"Focus Check · Camera Head {head}",
                "setup",
            )
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
        raise HTTPException(422, "Invalid or unsupported lens snapshot ZIP") from error


@router.post("/setup/focus/import-snapshot", response_model=DatasetManifest)
async def import_lens_snapshot(
    file: UploadFile = File(...), camera_head: int = Query(default=1, ge=1, le=64)
):
    _require("Operator")
    return await run_upload(_import_lens_snapshot, file.file, camera_head)


@router.get("/setup/focus-config")
def get_focus_config():
    return focus_configuration_payload(state.FOCUS_CONFIG)


@router.put("/setup/focus-config", response_model=FocusConfig)
def save_focus_config(req: FocusConfig):
    _require_setup()
    _require("Service")
    try:
        validate_focus_config(req)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    state.FOCUS_CONFIG = req
    state.save_model("focus_config.json", req)
    state.add_log(
        "info", f"Focus evaluation limits updated by {state.current_session().username}"
    )
    return req


@router.post("/setup/focus-check")
async def focus_check(req: FocusCheckRequest):
    s = _sample(_manifest(req.dataset_id), req.sample_id)
    if req.channel not in s.images:
        raise HTTPException(404, "Channel not found")
    try:
        payload = await run_worker(
            WorkLane.ANALYSIS,
            evaluate_focus,
            s.images[req.channel].absolute_path,
            req.channel,
            req.tab,
            state.FOCUS_CONFIG,
            state.current_session().role,
        )
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    return {**payload, "channel_name": _channel_name(req.channel)}


@router.post("/setup/focus/save-values")
async def save_focus_values(
    req: FocusCheckRequest, camera_head: int = Query(default=1, ge=1, le=64)
):
    sample = _sample(_manifest(req.dataset_id), req.sample_id)
    if req.channel not in sample.images:
        raise HTTPException(404, "Channel not found")
    try:
        payload = await run_worker(
            WorkLane.ANALYSIS,
            evaluate_focus,
            sample.images[req.channel].absolute_path,
            req.channel,
            req.tab,
            state.FOCUS_CONFIG,
            include_hidden=True,
        )
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    folder = output_folder("Focus Values", "focus_values")
    folder.mkdir(parents=True, exist_ok=True)
    name = (
        f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f')}_Head{camera_head}_Inbox.txt"
    )
    p = folder / name
    lines = [
        payload["note"],
        *[
            f"{x['label']}={x['value'] if x['value'] is not None else 'n/a'} status={x['status']} optimum={x['optimum']} acceptable={x['acceptable']}"
            for x in payload["metrics"]
        ],
    ]
    p.write_text("\n".join(lines), encoding="utf-8")
    return FileResponse(p, media_type="text/plain", filename=name)
