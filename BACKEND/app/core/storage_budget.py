"""Keep a configurable disk reserve for results, accounts and queue metadata."""

import shutil
from pathlib import Path

from fastapi import HTTPException

from app.core.config import settings


def ensure_storage_space(directory: Path, incoming: int = 0) -> None:
    reserve = settings.storage_min_free_mb * 1024 * 1024
    if shutil.disk_usage(directory).free < reserve + incoming:
        raise HTTPException(
            507, "Insufficient free storage; free space before continuing the upload"
        )
