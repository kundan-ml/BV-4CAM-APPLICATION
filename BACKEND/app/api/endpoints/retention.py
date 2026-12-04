"""Service-authorized, non-destructive dataset retention preview."""

import sqlite3

from fastapi import APIRouter, HTTPException, Query, Response

from app.api.dependencies import _require, _require_setup
from app.core.config import settings
from app.core.data_operations import run_data_io
from app.models.retention import RetentionPreview
from app.services.retention_preview import preview_retention

router = APIRouter()


@router.get("/maintenance/retention", response_model=RetentionPreview)
async def retention_preview(
    response: Response, older_than_days: int = Query(default=30, ge=1, le=3650)
):
    _require("Service")
    _require_setup()
    response.headers["Cache-Control"] = "no-store"
    try:
        return await run_data_io(
            preview_retention, settings.storage_path, older_than_days
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(
            503,
            "Retention preview is unavailable. Check the application data drive and diagnostics.",
        ) from error
