"""Camera HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.dependencies import _require, _require_setup
from app.core.config import settings
from app.models.camera import CameraSettings, CameraSystemConfig
from app.services import system_state as state
from app.services.settings_service import validate_camera_system

router = APIRouter()


@router.get("/setup/camera", response_model=CameraSettings)
def get_camera():
    return state.CAMERA_SETTINGS


@router.put("/setup/camera", response_model=CameraSettings)
def put_camera(req: CameraSettings):
    _require_setup()
    _require("Operator")
    if req.offset_x + req.width > 2456 or req.offset_y + req.height > 2058:
        raise HTTPException(422, "Width/height + offsets exceed sensor bounds")
    state.CAMERA_SETTINGS = req
    state.save_model("camera_settings.json", req)
    state.add_log("info", "Camera/triggerbox settings updated")
    return req


@router.get("/setup/camera-system", response_model=CameraSystemConfig)
def get_camera_system():
    return state.CAMERA_SYSTEM


@router.put("/setup/camera-system", response_model=CameraSystemConfig)
def put_camera_system(req: CameraSystemConfig):
    _require_setup()
    _require("Operator")
    try:
        validate_camera_system(req)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    state.CAMERA_SYSTEM = req
    state.save_model("camera_system.json", req)
    state.add_log(
        "info", "Camera system assignments/settings saved to development Outbox"
    )
    out = settings.storage_path / "Outbox" / "Machine"
    out.mkdir(parents=True, exist_ok=True)
    (out / "CameraSystem.json").write_text(
        req.model_dump_json(indent=2), encoding="utf-8"
    )
    return req
