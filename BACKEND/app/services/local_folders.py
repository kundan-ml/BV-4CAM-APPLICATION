"""Read-only folder navigation; image files stay on the inspection machine."""

import os
from pathlib import Path

from app.core.config import settings
from app.core.runtime_paths import application_root


def list_local_folders(path: str | None = None) -> dict:
    if not settings.allow_arbitrary_local_paths:
        raise PermissionError("Local path loading disabled")
    default = settings.default_dataset_path
    current = (
        Path(path).expanduser().resolve()
        if path
        else (default if default.is_dir() else application_root())
    )
    if not current.is_dir():
        raise FileNotFoundError(f"Folder does not exist: {current}")
    with os.scandir(current) as entries:
        folders = sorted(
            (
                {"name": entry.name, "path": str(current / entry.name)}
                for entry in entries
                if not entry.name.startswith(".")
                and entry.is_dir(follow_symlinks=False)
            ),
            key=lambda item: item["name"].casefold(),
        )
    return {
        "path": str(current),
        "parent": str(current.parent) if current.parent != current else None,
        "folders": folders[:500],
        "truncated": len(folders) > 500,
    }
