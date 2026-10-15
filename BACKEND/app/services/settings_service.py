"""Manual-compatible settings export and timeout calculations, without hardware writes."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.models.schemas import CameraSystemConfig, SystemSettings, UserSession

_SAVE_LOCK = threading.Lock()


def _replace_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def persist_settings(root: Path, config: SystemSettings, session: UserSession) -> Path:
    """Preserve active JSON behavior and leave a complete, audited Outbox copy.

    The browser does not write to PLCs or transfer Outbox files into an Inbox.
    Existing active settings are only replaced after the export succeeds.
    """
    active = root / "system_settings.json"
    outbox = root / "Outbox" / "Machine" / "Settings.json"
    exported = {
        **config.model_dump(mode="json"),
        "_audit": {
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "saved_by": session.username,
            "role": session.role,
            "format_version": 1,
        },
    }
    content = json.dumps(exported, indent=2, ensure_ascii=False).encode("utf-8")
    with _SAVE_LOCK:
        previous = outbox.read_bytes() if outbox.exists() else None
        _replace_bytes(outbox, content)
        try:
            _replace_bytes(active, config.model_dump_json(indent=2).encode("utf-8"))
        except OSError:
            if previous is not None:
                _replace_bytes(outbox, previous)
            else:
                outbox.unlink(missing_ok=True)
            raise
    return outbox


def timeout_schedule(config: SystemSettings, capacity: int) -> dict:
    """Fig.47, manual p42: (lens count - lens index) * spacing + timeout."""
    if not 1 <= capacity <= 64:
        raise ValueError("Tray capacity must be from 1 to 64")
    spacing = config.camera_trigger_pulse_distance_ms
    processing = config.image_processing_timeout_ms
    deadline = (capacity - 1) * spacing + processing
    return {
        "capacity": capacity,
        "trigger_spacing_ms": spacing,
        "processing_timeout_ms": processing,
        "formula": "(tray capacity - position) * trigger spacing + processing timeout",
        "runtime_enforced": False,
        "positions": [
            {
                "position": index,
                "trigger_offset_ms": (index - 1) * spacing,
                "allowed_time_ms": (capacity - index) * spacing + processing,
                "deadline_ms": deadline,
            }
            for index in range(1, capacity + 1)
        ],
    }


def validate_camera_system(config: CameraSystemConfig) -> None:
    """Validate the editable offline camera configuration, including legacy f."""
    if not 1 <= config.head_count <= 4:
        raise ValueError("Camera head count must be from 1 to 4")
    identifiers: set[str] = set()
    slots: set[tuple[int, str]] = set()
    assigned_macs: set[str] = set()
    for camera in config.cameras:
        if camera.head > config.head_count:
            raise ValueError(f"Camera {camera.id} refers to a head outside the configured head count")
        if camera.id in identifiers:
            raise ValueError(f"Camera ID {camera.id} is duplicated")
        identifiers.add(camera.id)
        slot = (camera.head, "n" if camera.channel == "f" else camera.channel)
        if slot in slots:
            raise ValueError(f"Head {camera.head} has more than one {slot[1]} camera")
        slots.add(slot)
        if camera.offset_x + camera.width > 2456 or camera.offset_y + camera.height > 2058:
            raise ValueError(f"Camera {camera.id} ROI exceeds sensor bounds")
        if camera.assigned:
            if camera.mac_address == "UNASSIGNED":
                raise ValueError(f"Enter a MAC address before assigning camera {camera.id}")
            if camera.mac_address in assigned_macs:
                raise ValueError(f"MAC address {camera.mac_address} is assigned more than once")
            assigned_macs.add(camera.mac_address)
