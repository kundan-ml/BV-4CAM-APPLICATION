"""Registration HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.api.dependencies import _manifest, _require, _require_setup, _sample
from app.core.workers import WorkLane, run_worker
from app.models.registration import RegistrationResult, RegistrationRunRequest
from app.services import registration_service

router = APIRouter()


@router.post("/registration/run", response_model=RegistrationResult)
async def registration_run(req: RegistrationRunRequest):
    _require_setup()
    _require("Operator")
    m = _manifest(req.dataset_id)
    s = _sample(m, req.sample_id)
    return await run_worker(
        WorkLane.ANALYSIS, registration_service.run_registration, m, s, req.camera_head
    )


@router.get("/registration/current")
def registration_current(camera_head: int | None = Query(default=None, ge=1, le=64)):
    return registration_service.current(camera_head)


@router.post("/registration/save-outbox")
def registration_outbox(camera_head: int | None = Query(default=None, ge=1, le=64)):
    _require_setup()
    _require("Operator")
    try:
        return {"saved": str(registration_service.save_outbox(camera_head))}
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))


@router.post("/registration/direct-inbox")
def registration_inbox(
    camera_head: int | None = Query(default=None, ge=1, le=64),
    confirmed: bool = Query(default=False),
):
    _require_setup()
    _require("Service")
    if not confirmed:
        raise HTTPException(
            409,
            "Confirm direct Inbox replacement before continuing. The previous registration will be archived.",
        )
    try:
        return {
            "saved": str(registration_service.direct_inbox(camera_head)),
            "calibration_status": "offline-estimate",
            "applied_to_inference": False,
        }
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))
