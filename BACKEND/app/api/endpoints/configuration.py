"""Configuration HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.dependencies import _require
from app.models.storage import ErrorClass, ImageFilterSettings, StorageRuntime
from app.services import storage_service
from app.services import system_state as state
from app.services.status_legend import get_status_legend, update_status_legend

router = APIRouter()

ERROR_CLASSES = [
    ErrorClass(key="bubble", label="Bubble", color="#3b82f6", symbol="●"),
    ErrorClass(key="star-crack", label="Star Crack", color="#f97316", symbol="✦"),
    ErrorClass(key="edge-error", label="Edge error", color="#d946ef", symbol="◖"),
    ErrorClass(
        key="bump-crosslinking",
        label="Bump with crosslinking",
        color="#ec4899",
        symbol="●",
    ),
    ErrorClass(key="crack", label="Crack", color="#ef4444", symbol="╱"),
    ErrorClass(key="roadmaps", label="Roadmaps", color="#d4a017", symbol="≋"),
    ErrorClass(key="inclusion", label="Inclusion", color="#67e8f9", symbol="◆"),
    ErrorClass(key="under-dosed", label="Under-dosed KL", color="#38bdf8", symbol="◌"),
    ErrorClass(key="surface", label="Surface defects", color="#fb7185", symbol="◍"),
    ErrorClass(key="material-foam", label="Material foam", color="#c2b280", symbol="○"),
    ErrorClass(key="printing", label="Printing errors", color="#14b8a6", symbol="▣"),
    ErrorClass(
        key="pseudo",
        label="Pseudo errors",
        color="#f472b6",
        symbol="P",
        severity="WARN",
    ),
    ErrorClass(
        key="ml-pseudo",
        label="ML pseudo error",
        color="#20b2aa",
        symbol="ML",
        severity="WARN",
    ),
]

HISTORY_SYMBOLS = [
    {"key": "OK", "label": "OK", "symbol": "●", "color": "#35dd83"},
    {"key": "OK_SCM", "label": "OK (SCM corrected)", "symbol": "◉", "color": "#35dd83"},
    {"key": "LENS_MISSING", "label": "KL not found", "symbol": "●", "color": "#ef4444"},
    {"key": "NOT_INFLATED", "label": "Not inflated", "symbol": "◐", "color": "#ef4444"},
    {
        "key": "ILLUMINATION",
        "label": "Illumination error",
        "symbol": "L",
        "color": "#111827",
    },
    {"key": "RECORDING", "label": "Recording error", "symbol": "E", "color": "#111827"},
    {
        "key": "NO_PARAMS",
        "label": "No test parameters",
        "symbol": "P",
        "color": "#111827",
    },
    {
        "key": "NO_JOB",
        "label": "No verification task",
        "symbol": "×",
        "color": "#e5e7eb",
    },
    {"key": "TEST_ERROR", "label": "Test error", "symbol": "!", "color": "#ef4444"},
    {"key": "LENS_ERROR", "label": "Error on lens", "symbol": "●", "color": "#ef4444"},
]


@router.get("/config/error-map")
def error_map():
    return {
        "lens_error_classes": [x.model_dump() for x in ERROR_CLASSES],
        "history_symbols": HISTORY_SYMBOLS,
    }


@router.get("/config/status-symbol-legend")
def status_symbol_legend():
    return get_status_legend()


@router.put("/config/status-symbol-legend")
def put_status_symbol_legend(payload: dict):
    _require("Administrator")
    try:
        legend = update_status_legend(payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    state.add_log("info", "Status symbol legend updated")
    return legend


@router.get("/config/image-filters", response_model=ImageFilterSettings)
def get_filters():
    return state.IMAGE_FILTERS


@router.put("/config/image-filters", response_model=ImageFilterSettings)
def put_filters(req: ImageFilterSettings):
    return storage_service.save_filters(req)


@router.get("/storage/state", response_model=StorageRuntime)
def storage_state():
    storage_service.tick()
    return state.STORAGE_RUNTIME


@router.post("/storage/start", response_model=StorageRuntime)
def storage_start():
    try:
        return storage_service.start("manual")
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


@router.post("/storage/stop", response_model=StorageRuntime)
def storage_stop():
    try:
        return storage_service.stop("manual")
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error


@router.get("/logs")
def logs(limit: int = 200):
    return {"items": state.get_logs(limit)}
