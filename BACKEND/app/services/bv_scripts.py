"""Truthful selection for the one procedure exported by the DSM bridge."""

from __future__ import annotations

from app.core.config import settings

SCRIPT_NAME = "DSM_BV.hdev"
LENS_TYPE = "DSM BV"


def available_scripts(bridge_version: str) -> list[dict]:
    candidates = []
    if settings.algorithm_path is not None:
        candidates.append(settings.algorithm_path)
    if settings.halcon_bridge_path is not None:
        candidates.append(settings.halcon_bridge_path.parent.parent / "DSM BV 4Cam")
    ready = bridge_version not in {"unknown", "dsm-halcon-unavailable"}
    if not ready and not any((root / SCRIPT_NAME).is_file() for root in candidates):
        return []
    return [
        {
            "lens_type": LENS_TYPE,
            "name": SCRIPT_NAME,
            "loaded": ready,
            "procedure": "Inspection",
            "note": "One combined four-camera evaluation; no separate MFL/SPH/TOR exports.",
        }
    ]


def validate_requested_script(script: str | None, lens_type: str | None = None) -> None:
    if script and script != SCRIPT_NAME:
        raise ValueError(
            f"Unsupported inspection script: {script}. This bridge exports only {SCRIPT_NAME} / Inspection."
        )
    if lens_type and lens_type not in {"AUTO", LENS_TYPE}:
        raise ValueError(
            f"Unsupported lens type: {lens_type}. This bridge supports AUTO or {LENS_TYPE}."
        )
