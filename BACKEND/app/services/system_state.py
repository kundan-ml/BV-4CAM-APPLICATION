from __future__ import annotations

import json
import threading
import warnings
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.core.roles import has_role
from app.models.auth import UserSession
from app.models.camera import CameraSettings, CameraSystemConfig
from app.models.focus import FocusConfig
from app.models.storage import ImageFilterSettings, StorageRuntime
from app.models.system import SystemSettings

MODE = "AUTO"


def _json_file(name: str) -> Path:
    p = settings.storage_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_model(name: str, model, default):
    p = _json_file(name)
    if p.exists():
        try:
            return model.model_validate_json(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            # Stricter manual validation must never silently overwrite a user's
            # existing configuration with defaults during backend startup.
            warnings.warn(
                f"Unable to load {name}; the existing file has been preserved. Defaults are used in memory until the configuration is corrected.",
                RuntimeWarning,
                stacklevel=2,
            )
            return default
    p.write_text(default.model_dump_json(indent=2), encoding="utf-8")
    return default


SYSTEM_SETTINGS = _load_model("system_settings.json", SystemSettings, SystemSettings())
CAMERA_SETTINGS = _load_model("camera_settings.json", CameraSettings, CameraSettings())
CAMERA_SYSTEM = _load_model(
    "camera_system.json", CameraSystemConfig, CameraSystemConfig()
)
IMAGE_FILTERS = _load_model(
    "image_filters.json", ImageFilterSettings, ImageFilterSettings()
)
FOCUS_CONFIG = _load_model("focus_config.json", FocusConfig, FocusConfig())
STORAGE_RUNTIME = _load_model("storage_runtime.json", StorageRuntime, StorageRuntime())
SESSION = _load_model("session.json", UserSession, UserSession())
REQUEST_SESSION: ContextVar[UserSession | None] = ContextVar(
    "bv4cam_request_user", default=None
)


def current_session() -> UserSession:
    # Direct station-local commands/tests may provide SESSION explicitly. HTTP
    # requests always bind an authenticated user or NoUser in their own context.
    scoped = REQUEST_SESSION.get()
    return scoped if scoped is not None else SESSION


def save_model(name: str, obj):
    from app.services.settings_service import _replace_bytes

    _replace_bytes(_json_file(name), obj.model_dump_json(indent=2).encode("utf-8"))


_log_lock = threading.RLock()


def add_log(level: str, message: str):
    now = datetime.now(timezone.utc)
    rec = {"time": now.isoformat(), "level": level, "message": message}
    with _log_lock:
        root = settings.storage_path / "logs" / now.strftime("%G-W%V")
        root.mkdir(parents=True, exist_ok=True)
        with (root / f"{now.strftime('%A')}.jsonl").open(
            "a", encoding="utf-8"
        ) as output:
            output.write(json.dumps(rec) + "\n")
        with (root / f"{now.strftime('%A')}.txt").open("a", encoding="utf-8") as output:
            output.write(f"{rec['time']} [{level.upper()}] {message}\n")
    return rec


def get_logs(limit: int = 200):
    limit = max(1, min(limit, 10000))
    root = settings.storage_path / "logs"
    paths = [root / "system.jsonl"]
    if root.exists():
        weeks = sorted(
            (
                path
                for path in root.iterdir()
                if path.is_dir() and path.name[:4].isdigit() and "-W" in path.name
            ),
            reverse=True,
        )[:8]
        paths.extend(path for week in weeks for path in week.glob("*.jsonl"))
    rows = []
    with _log_lock:
        for path in paths:
            if not path.is_file():
                continue
            with path.open(encoding="utf-8") as source:
                lines = deque(source, maxlen=limit)
            for line in lines:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get("time"), str):
                        rows.append(row)
                except ValueError:
                    continue
    return sorted(rows, key=lambda row: row["time"])[-limit:]


def can(required: str) -> bool:
    session = current_session()
    return (session.logged_in or required == "NoUser") and has_role(
        session.role, required
    )
