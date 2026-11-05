"""Focus HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.api.dependencies import (
    _channel_name,
    _manifest,
    _require,
    _require_setup,
    _sample,
)
from app.core.config import settings
from app.core.workers import WorkLane, run_worker
from app.models.focus import FocusCheckRequest, FocusConfig
from app.services import system_state as state
from app.services.focus_checks import (
    configuration_payload as focus_configuration_payload,
)
from app.services.focus_checks import (
    evaluate as evaluate_focus,
)
from app.services.focus_checks import (
    validate_config as validate_focus_config,
)

router = APIRouter()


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
    except ValueError as error:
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
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    folder = settings.storage_path / "focus_values"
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
