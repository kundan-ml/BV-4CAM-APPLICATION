"""Private metadata backup and non-destructive package validation."""

import logging
import sqlite3

from fastapi import APIRouter, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse

from app.api.dependencies import _require, _require_setup
from app.api.endpoints.diagnostics import _require_idle_inspection
from app.core.data_operations import active_data_operations, run_data_io
from app.core.upload_workers import active_upload_operations
from app.models.maintenance import MetadataBackupPreview
from app.services import metadata_backup
from app.services import system_state as state
from app.services.frame_inspection import frame_transaction
from app.services.workstation_diagnostics import recording_diagnostic

router = APIRouter()


def _require_backup_idle(*, own_data_operation: bool = False) -> None:
    _require_setup()
    _require_idle_inspection()
    if active_upload_operations() or active_data_operations() > int(own_data_operation):
        raise HTTPException(
            409,
            "Wait for uploads and archive operations to finish before creating a backup",
        )
    recording = recording_diagnostic()
    if (
        recording.active
        or recording.scheduled
        or recording.pending_lenses
        or recording.failed_lenses
        or not recording.queue_available
    ):
        raise HTTPException(
            409,
            "Stop recording and finish or recover queued image saves before creating a backup",
        )


@router.post("/maintenance/backup")
async def create_metadata_backup():
    _require("Administrator")
    _require_backup_idle()
    async with frame_transaction():
        _require_backup_idle()
        try:
            target = await run_data_io(
                metadata_backup.create_backup,
                lambda: _require_backup_idle(own_data_operation=True),
            )
        except metadata_backup.BackupError as error:
            raise HTTPException(422, str(error)) from error
        except (OSError, sqlite3.Error) as error:
            raise HTTPException(
                503,
                "Unable to create metadata backup. Check destination space and permissions; existing data was not changed.",
            ) from error
    try:
        state.add_log(
            "info",
            "Private metadata backup created by administrator; images and licences excluded",
        )
    except OSError:
        logging.getLogger(__name__).warning(
            "Metadata backup completed but audit logging was unavailable"
        )
    return FileResponse(
        target,
        media_type="application/zip",
        filename=target.name,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/maintenance/backup/validate", response_model=MetadataBackupPreview)
async def validate_metadata_backup(file: UploadFile, response: Response):
    _require("Administrator")
    response.headers["Cache-Control"] = "no-store"
    try:
        if file.size is not None and file.size > metadata_backup.MAX_ARCHIVE_BYTES:
            raise metadata_backup.BackupError(
                "Backup ZIP exceeds the 128 MiB upload limit."
            )
        return await run_data_io(metadata_backup.validate_backup, file.file)
    except metadata_backup.BackupError as error:
        raise HTTPException(422, str(error)) from error
    finally:
        await file.close()
