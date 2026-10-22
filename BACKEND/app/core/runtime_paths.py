"""Separate permanent machine data from PyInstaller's temporary resources."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2]


def portable_mode() -> bool:
    return bool(getattr(sys, "frozen", False) or os.environ.get("LENS_DATA_DIR"))


def application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return SOURCE_ROOT


def resource_root() -> Path:
    return Path(getattr(sys, "_MEIPASS", SOURCE_ROOT)).resolve()


def data_directory() -> Path:
    configured = os.environ.get("LENS_DATA_DIR", "").strip()
    path = (
        Path(os.path.expandvars(configured)).expanduser()
        if configured
        else application_root() / "data"
    )
    return (path if path.is_absolute() else application_root() / path).resolve()


def path_base() -> Path:
    return data_directory() if portable_mode() else SOURCE_ROOT


def resolve_runtime_path(value: str, base: Path | None = None) -> Path:
    path = Path(os.path.expandvars(value)).expanduser()
    return (path if path.is_absolute() else (base or path_base()) / path).resolve()


def settings_json_file() -> Path:
    configured = os.environ.get("LENS_CONFIG_FILE", "").strip()
    return (
        resolve_runtime_path(configured, data_directory())
        if configured
        else data_directory() / "config.json"
    )


def env_files() -> tuple[Path, ...]:
    override = os.environ.get("LENS_ENV_FILE", "").strip()
    if override:
        path = resolve_runtime_path(override, data_directory())
        if not path.is_file():
            raise ValueError(f"Configuration environment file does not exist: {path}")
        return (path,)
    if portable_mode():
        return (data_directory() / "config.env", data_directory() / ".env")
    return (SOURCE_ROOT / "env", SOURCE_ROOT / ".env")


def config_file(name: str) -> Path:
    root = data_directory() if portable_mode() else SOURCE_ROOT
    return root / "config" / name


def resource_file(name: str) -> Path:
    if getattr(sys, "frozen", False):
        return resource_root() / "resources" / "backend" / name
    return SOURCE_ROOT / name


def ensure_config_file(name: str) -> Path:
    """Seed mutable defaults once; never replace an operator's saved file."""
    target = config_file(name)
    if not portable_mode() or target.exists():
        return target
    source = resource_file(f"config/{name}")
    if source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with source.open("rb") as original, target.open("xb") as output:
                shutil.copyfileobj(original, output)
        except FileExistsError:
            pass
    return target
