from __future__ import annotations

import json

from app.core.runtime_paths import ensure_config_file

TRAY_LAYOUT_PATH = ensure_config_file("tray-layout.json")
DEFAULT_LAYOUT = {"images_per_tray": 16, "supported_images_per_tray": [12, 14, 16]}


def get_tray_layout() -> dict[str, object]:
    try:
        layout = json.loads(TRAY_LAYOUT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        layout = DEFAULT_LAYOUT.copy()
    supported = sorted(
        {
            int(value)
            for value in layout.get("supported_images_per_tray", [])
            if 1 <= int(value) <= 64
        }
    )
    if not supported:
        supported = list(DEFAULT_LAYOUT["supported_images_per_tray"])
    capacity = int(layout.get("images_per_tray", supported[-1]))
    if capacity not in supported:
        capacity = supported[-1]
    return {"images_per_tray": capacity, "supported_images_per_tray": supported}


def set_images_per_tray(capacity: int) -> dict[str, object]:
    layout = get_tray_layout()
    supported = layout["supported_images_per_tray"]
    if capacity not in supported:
        raise ValueError(
            f"Tray capacity must be one of: {', '.join(map(str, supported))}"
        )
    payload = {**layout, "images_per_tray": capacity}
    TRAY_LAYOUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = TRAY_LAYOUT_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(TRAY_LAYOUT_PATH)
    return payload
