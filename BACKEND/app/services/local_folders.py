"""Read-only folder navigation; image files stay on the inspection machine."""

import os
from pathlib import Path

from app.core.config import settings
from app.core.runtime_paths import application_root


def _import_roots(*, network_request: bool) -> tuple[Path, ...]:
    if not settings.allow_arbitrary_local_paths:
        raise PermissionError("Local path loading disabled")
    roots = tuple(
        dict.fromkeys(
            Path(path).expanduser().resolve()
            for path in settings.dataset_import_roots
            if path.strip() and Path(path).expanduser().is_absolute()
        )
    )
    if not roots and (
        settings.dataset_import_roots
        or network_request
        or settings.app_host not in {"127.0.0.1", "::1", "localhost"}
    ):
        raise PermissionError(
            "Configure DATASET_IMPORT_ROOTS on the backend to browse or read server folders"
        )
    return roots


def _resolve_folder(path: str, roots: tuple[Path, ...]) -> Path:
    if not path.strip():
        raise ValueError("Enter a dataset folder path")
    current = Path(path).expanduser().resolve()
    if roots and not any(current.is_relative_to(root) for root in roots):
        raise PermissionError("Folder is outside the approved dataset roots")
    return current


def resolve_import_folder(path: str, *, network_request: bool = False) -> Path:
    return _resolve_folder(path, _import_roots(network_request=network_request))


def list_local_folders(
    path: str | None = None, *, network_request: bool = False
) -> dict:
    roots = _import_roots(network_request=network_request)
    if roots and not path:
        return {
            "path": "",
            "parent": None,
            "folders": [{"name": str(root), "path": str(root)} for root in roots],
            "truncated": False,
        }
    default = settings.default_dataset_path
    current = (
        _resolve_folder(path, roots)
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
        "parent": (
            ""
            if current in roots
            else str(current.parent)
            if current.parent != current
            else None
        ),
        "folders": folders[:500],
        "truncated": len(folders) > 500,
    }
