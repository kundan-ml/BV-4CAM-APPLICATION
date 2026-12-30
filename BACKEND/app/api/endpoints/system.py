"""System HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.api.dependencies import _require, _require_setup
from app.core.build_identity import NOT_REPORTED, build_identity
from app.core.config import settings
from app.core.engine_workers import engine_workers
from app.core.upload_workers import active_upload_operations
from app.core.workers import WorkLane, run_worker
from app.engines.selection import validate_selected_ml as validate_ml_available
from app.hardware.station import hardware_summary
from app.models.system import (
    FeatureCapability,
    ModeRequest,
    SystemSettings,
    VersionInfo,
)
from app.services import registration_service
from app.services import system_state as state
from app.services.halcon_adapter import BRIDGE
from app.services.jobs import job_cache_status
from app.services.settings_service import persist_settings, timeout_schedule
from app.services.tray_layout import get_tray_layout, set_images_per_tray

router = APIRouter()


@router.get("/health")
def health():
    worker_status = engine_workers.snapshot()
    bridge = getattr(BRIDGE, "version", "unknown")
    mode = state.SYSTEM_SETTINGS.inspection_model_type
    inspection_error = worker_status["cleanup_error"]
    if mode in {"ml", "both"}:
        try:
            if state.SYSTEM_SETTINGS.inspection_pipeline:
                for model in state.SYSTEM_SETTINGS.inspection_pipeline:
                    if model == "detection" and req.detection_profile == "tiled":
                        validate_ml_available(model, detection_profile="tiled")
                    elif model == "detection" and state.SYSTEM_SETTINGS.detection_profile == "tiled":
                        validate_ml_available(model, detection_profile="standard")
                    elif model != "rule-based":
                        validate_ml_available(model)
            else:
                validate_ml_available()
        except (OSError, ValueError) as error:
            inspection_error = str(error)
    return {
        "ok": True,
        "service": settings.app_name,
        "bridge": bridge,
        "halcon_ready": bridge != "dsm-halcon-unavailable",
        "halcon_error": getattr(BRIDGE, "reason", None),
        "inspection_model_type": mode,
        "inspection_ready": inspection_error is None
        and (mode == "ml" or bridge != "dsm-halcon-unavailable"),
        "inspection_error": inspection_error,
        "inference_workers": worker_status,
        "job_cache": job_cache_status(),
        "active_upload_operations": active_upload_operations(),
        "mode": state.MODE,
        "user": state.current_session().model_dump(),
    }


@router.get("/system/info")
def system_info():
    settings_payload = state.SYSTEM_SETTINGS.model_dump()
    settings_payload["wt_capacity"] = get_tray_layout()["images_per_tray"]
    return {
        "app": settings.app_name,
        "version": build_identity().get("application_version", NOT_REPORTED),
        "mode": state.MODE,
        "bridge": getattr(BRIDGE, "version", "unknown"),
        "settings": settings_payload,
        "hardware": hardware_summary(),
        "session": state.current_session().model_dump(),
    }


@router.get("/system/capabilities")
def capabilities():
    return [
        x.model_dump()
        for x in [
            FeatureCapability(
                id="offline-folder",
                title="Offline folder / BV evaluation",
                implemented=True,
                mode="offline",
                notes="BMP/TIFF input, sequential DSM evaluation; exported DSM script only",
            ),
            FeatureCapability(
                id="wt-history",
                title="WT history / ring buffer",
                implemented=True,
                mode="offline",
                notes="History matrix, hold, archive and icon legend",
            ),
            FeatureCapability(
                id="lens-viewer",
                title="Lens display",
                implemented=True,
                mode="offline",
                notes="Canvas pan/zoom, gray value, crosshair, defects, H/D channels",
            ),
            FeatureCapability(
                id="image-storage",
                title="Image filter & storage",
                implemented=True,
                mode="offline",
                notes="Filtered quotas, real BMP/TIF encoding, metadata and anchored recurrence scheduler",
            ),
            FeatureCapability(
                id="registration",
                title="Registration",
                implemented=True,
                mode="offline",
                notes="Measured per-head square-grid alignment, live camera verification in Setup, and Inbox/Outbox export for review. Registering does not apply corrections to DSM.",
            ),
            FeatureCapability(
                id="focus",
                title="Focus / Lens / Lighting / hardware jig",
                implemented=False,
                mode="offline",
                notes="Measured brightness, contrast and sharpness with per-channel limits; calibrated jig geometry unavailable",
            ),
            FeatureCapability(
                id="camera",
                title="Basler camera commissioning",
                implemented=True,
                mode="local-pylon",
                notes="Local SDK discovery, camera assignments, exposure/gain, full-frame snapshots, ML tests and PFS import. Requires installed SDK and drivers; production triggering requires PLC integration.",
            ),
            FeatureCapability(
                id="statistics",
                title="Yield and statistics",
                implemented=True,
                mode="offline",
                notes="Real completed-tray yield history and periodic cumulative CSV export with retention for service-owned CSV files",
            ),
            FeatureCapability(
                id="plc",
                title="PLC automatic production control",
                implemented=False,
                mode="hardware-ready",
                notes="UI/API contract prepared; Beckhoff ADS mapping still requires the real PLC variable list",
            ),
        ]
    ]


@router.post("/system/mode")
async def set_mode(req: ModeRequest):
    from app.core.camera_operations import camera_inspection_active

    if camera_inspection_active():
        raise HTTPException(
            409,
            "Stop automatic inspection on the Dashboard or wait for the camera test to finish",
        )
    if req.mode == "SETUP":
        _require("Operator")
    state.MODE = req.mode
    state.add_log("info", f"Mode changed to {req.mode}")
    return {"mode": state.MODE}


@router.get("/system/settings", response_model=SystemSettings)
def get_settings():
    return state.SYSTEM_SETTINGS


@router.get("/system/output-location")
def get_output_location():
    return {"path": state.SYSTEM_SETTINGS.output_directory}


@router.put("/system/settings", response_model=SystemSettings)
def put_settings(req: SystemSettings):
    _require_setup()
    _require("Service")
    from app.core.camera_operations import camera_inspection_active

    if camera_inspection_active():
        raise HTTPException(
            409, "Wait for the camera inspection to finish before changing settings"
        )
    if "detection_profile" not in req.model_fields_set:
        req.detection_profile = state.SYSTEM_SETTINGS.detection_profile
    changing_model = (
        req.inspection_model_type,
        req.ml_model_type,
        req.inspection_pipeline,
        req.pipeline_execution,
        req.detection_profile,
    ) != (
        state.SYSTEM_SETTINGS.inspection_model_type,
        state.SYSTEM_SETTINGS.ml_model_type,
        state.SYSTEM_SETTINGS.inspection_pipeline,
        state.SYSTEM_SETTINGS.pipeline_execution,
        state.SYSTEM_SETTINGS.detection_profile,
    )
    changing_output = req.output_directory != state.SYSTEM_SETTINGS.output_directory
    if changing_model or changing_output:
        from app.services.jobs import JOBS, TASKS

        if any(job.status in {"running", "queued"} for job in JOBS.values()) or any(
            not task.done() for task in TASKS.values()
        ):
            raise HTTPException(
                409,
                "Finish or stop the current inspection before changing the model or storage location",
            )
        if changing_model and req.inspection_model_type in {"ml", "both"}:
            try:
                for model in req.inspection_pipeline or [req.ml_model_type]:
                    if model != "rule-based":
                        validate_ml_available(model)
            except (OSError, ValueError) as error:
                raise HTTPException(422, str(error)) from error
    if changing_output:
        from app.services.output_storage import validate_output_directory

        if state.STORAGE_RUNTIME.active or state.STORAGE_RUNTIME.schedule_key:
            raise HTTPException(409, "Stop image storage before changing its location")
        try:
            req.output_directory = validate_output_directory(req.output_directory)
        except (ValueError, OSError) as error:
            raise HTTPException(
                422, f"Cannot use the storage location: {error}"
            ) from error
    try:
        persist_settings(settings.storage_path, req, state.current_session())
    except OSError as exc:
        raise HTTPException(
            503,
            "Unable to save active settings and Settings Outbox; check storage permissions",
        ) from exc
    state.SYSTEM_SETTINGS = req
    state.add_log(
        "info",
        f"General system settings updated and saved to Outbox by {state.current_session().username}",
    )
    return req


@router.put("/system/wt-capacity")
def put_wt_capacity(payload: dict):
    _require("Administrator")
    try:
        capacity = int(payload.get("capacity"))
    except (TypeError, ValueError):
        raise HTTPException(422, "Capacity must be an integer")
    try:
        layout = set_images_per_tray(capacity)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    state.SYSTEM_SETTINGS.wt_capacity = capacity
    state.save_model("system_settings.json", state.SYSTEM_SETTINGS)
    state.add_log("info", f"WT capacity changed to {capacity}")
    return {"capacity": capacity, "supported": layout["supported_images_per_tray"]}


@router.get("/system/tray-layout")
def tray_layout():
    return get_tray_layout()


@router.get("/system/version", response_model=VersionInfo)
def version_info():
    reg = registration_service.current()
    from app.engines.pipeline import _configuration_snapshot
    from app.services.workstation_diagnostics import selected_pipeline

    bridge = getattr(BRIDGE, "version", None)
    models = [name for name in selected_pipeline() if name != "rule-based"]
    return VersionInfo(
        software_version=build_identity().get("application_version", NOT_REPORTED),
        parameter_versions={},
        library_version=bridge
        if isinstance(bridge, str) and bridge != "dsm-halcon-unavailable"
        else NOT_REPORTED,
        machine_learning_active=bool(models),
        ml_model_id=", ".join(
            _configuration_snapshot(name).get("configured_model", NOT_REPORTED)
            for name in models
        )
        or NOT_REPORTED,
        smart_cuvette_memory_active=False,
        last_registration=reg.get("created_at") or NOT_REPORTED,
        lookup_table=NOT_REPORTED,
    )


@router.get("/system/provenance")
async def provenance_info():
    _require("Operator")
    from app.services.inspection_provenance import version_details

    return await run_worker(WorkLane.MAINTENANCE, version_details)


@router.get("/system/timeout-table")
def timeout_table():
    return timeout_schedule(
        state.SYSTEM_SETTINGS, int(get_tray_layout()["images_per_tray"])
    )


@router.get("/system/manual")
def manual():
    p = settings.manual_path
    if not p.exists():
        raise HTTPException(404, "Manual not bundled")
    return FileResponse(p, media_type="application/pdf", filename=p.name)


@router.get("/system/folder-structure")
def folder_structure():
    return {
        "main": "Oklin3-compatible development storage",
        "folders": [
            {
                "name": "Inbox",
                "purpose": "Quality-relevant active parameters / registration",
            },
            {
                "name": "Outbox",
                "purpose": "Changed quality-relevant setup parameters awaiting transfer",
            },
            {
                "name": "LocalSettings",
                "purpose": "Installation-local non quality-relevant settings",
            },
            {"name": "Logs", "purpose": "System messages"},
            {"name": "Ringbuffer_Archives", "purpose": "Archived WT history images"},
            {"name": "Snapshots", "purpose": "Lens snapshots"},
            {"name": "Optimization", "purpose": "Filtered image storage"},
        ],
    }
