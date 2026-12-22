"""Shared permission and catalog lookups; no endpoint implementations."""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException

from app.models.focus import MetricLimit
from app.services import system_state as state
from app.services.catalog import SETUP_IMAGE_SUFFIXES, get_sample, load_manifest


def _manifest(id):
    try:
        return load_manifest(id)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _sample(ds, sid):
    try:
        return get_sample(ds, sid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


def _normalize_scan_root(root: Path) -> Path:
    entries = list(root.iterdir()) if root.is_dir() else []
    if any(
        path.is_file() and path.suffix.lower() in SETUP_IMAGE_SUFFIXES
        for path in entries
    ):
        return root
    dirs = [path for path in entries if path.is_dir()]
    if len(dirs) == 1 and any(dirs[0].rglob("*.bmp")):
        return dirs[0]
    return root


def _require(role: str):
    if not state.can(role):
        raise HTTPException(
            403,
            f"{role} permission required; current role is {state.current_session().role}",
        )


def _require_setup():
    if state.MODE != "SETUP":
        raise HTTPException(409, "This function is only available in SETUP mode")


def _channel_name(ch: str) -> str:
    return state.SYSTEM_SETTINGS.channel_labels.get(ch, ch.upper())


def _metric_color(value: float, limit: MetricLimit) -> str:
    if limit.optimum_min <= value <= limit.optimum_max:
        return "green"
    if limit.acceptable_min <= value <= limit.acceptable_max:
        return "yellow"
    return "red"
