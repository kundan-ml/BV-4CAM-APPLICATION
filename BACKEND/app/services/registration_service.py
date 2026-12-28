from __future__ import annotations

import json
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.algorithms.registration.offline_estimate import estimate_transforms
from app.core.config import settings
from app.models.datasets import DatasetManifest, SampleRecord
from app.models.registration import (
    CameraCalibration,
    RegistrationMethod,
    RegistrationResult,
)
from app.services import system_state as state

_LOCK = threading.RLock()


def _head(value: int) -> int:
    if not 1 <= value <= 64:
        raise ValueError("Camera head must be between 1 and 64")
    return value


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_registration(
    manifest: DatasetManifest, sample: SampleRecord, camera_head: int = 1
) -> RegistrationResult:
    _head(camera_head)
    transforms = estimate_transforms(sample)
    result = RegistrationResult(
        camera_head=camera_head,
        dataset_id=manifest.id,
        sample_id=sample.id,
        transforms=transforms,
        created_at=datetime.now(timezone.utc),
        user=state.current_session().username,
        note="Unverified compatibility estimate, including assumed 14737 µm reference width. Real registration and scale calibration are not connected to HALCON.",
    )
    with _LOCK:
        folder = settings.storage_path / "registration"
        payload = result.model_dump(mode="json")
        _atomic_json(folder / f"head-{camera_head}.json", payload)
        _atomic_json(folder / "current.json", payload)
    state.add_log(
        "info",
        f"Offline registration estimate calculated for head {camera_head}, sample {sample.id}",
    )
    return result


def measure_registration(
    manifest: DatasetManifest,
    sample: SampleRecord,
    camera_head: int,
    method: RegistrationMethod,
    serials: dict[str, str] | None = None,
) -> CameraCalibration:
    # Import numerical libraries only when the calibration features are used.
    from app.algorithms.registration.calibrate import calibrate

    width, height, channels = calibrate(
        {
            channel: Path(image.absolute_path)
            for channel, image in sample.images.items()
        },
        method,
    )
    result = CameraCalibration(
        run_id=uuid.uuid4().hex,
        camera_head=_head(camera_head),
        dataset_id=manifest.id,
        sample_id=sample.id,
        created_at=datetime.now(timezone.utc),
        user=state.current_session().username,
        method=method,
        width=width,
        height=height,
        channels=channels,
        camera_serials=serials or {},
    )
    with _LOCK:
        folder = settings.storage_path / "registration"
        payload = result.model_dump(mode="json")
        _atomic_json(folder / f"head-{camera_head}.json", payload)
        _atomic_json(folder / "current.json", payload)
    state.add_log(
        "info",
        f"Measured {method} registration for head {camera_head}, sample {sample.id}",
    )
    return result


def selected_calibration(head: int, run_id: str) -> CameraCalibration:
    payload = current(head)
    if (
        payload.get("run_id") != run_id
        or payload.get("calibration_status") != "measured-grid"
    ):
        raise FileNotFoundError(
            "This calibration has changed. Reopen Registration to load the latest result."
        )
    return CameraCalibration.model_validate(payload)


def current(camera_head: int | None = None) -> dict:
    with _LOCK:
        folder = settings.storage_path / "registration"
        path = folder / (
            f"head-{_head(camera_head)}.json"
            if camera_head is not None
            else "current.json"
        )
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        # Read legacy data in place; GET never migrates or overwrites it.
        legacy = folder / "current.json"
        if camera_head is not None and legacy.exists():
            payload = json.loads(legacy.read_text(encoding="utf-8"))
            if payload.get("camera_head") == camera_head:
                return payload
        return {}


def inbox_registration(camera_head: int = 1) -> dict:
    """Read active registration without interpreting an estimate as calibrated."""
    head = _head(camera_head)
    machine = settings.storage_path / "Inbox" / "Machine"
    path = machine / f"Head{head}" / "Registration.json"
    if not path.exists() and head == 1:
        path = machine / "Registration.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _selected(camera_head: int | None) -> tuple[int, dict]:
    payload = current(camera_head)
    if not payload:
        raise FileNotFoundError(
            "No registration has been calculated for this camera head"
        )
    return _head(int(payload["camera_head"])), payload


def save_outbox(camera_head: int | None = None) -> Path:
    with _LOCK:
        head, payload = _selected(camera_head)
        machine = settings.storage_path / "Outbox" / "Machine"
        target = machine / f"Head{head}" / "Registration.json"
        _atomic_json(target, payload)
        if head == 1:
            _atomic_json(machine / "Registration.json", payload)
    state.add_log("info", f"Registration for head {head} saved to Outbox: {target}")
    return target


def direct_inbox(camera_head: int | None = None) -> Path:
    with _LOCK:
        head, payload = _selected(camera_head)
        machine = settings.storage_path / "Inbox" / "Machine"
        target = machine / f"Head{head}" / "Registration.json"
        legacy = machine / "Registration.json"
        previous = (
            target
            if target.exists()
            else legacy
            if head == 1 and legacy.exists()
            else None
        )
        if previous is not None:
            archive = machine / "RegistrationArchive" / f"Head{head}"
            archive.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
            backup = archive / f"registration_{stamp}_{uuid.uuid4().hex[:6]}.zip"
            with zipfile.ZipFile(backup, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.write(previous, "Registration.json")
                bundle.writestr(
                    "change.txt",
                    f"time={datetime.now(timezone.utc).isoformat()}\nuser={state.current_session().username}\ncamera_head={head}\ncalibration_status={payload.get('calibration_status', 'offline-estimate')}\n",
                )
            # Prune only this head's owned ZIPs; preserve legacy directories.
            for old in sorted(
                archive.glob("registration_*.zip"),
                key=lambda item: item.stat().st_mtime_ns,
                reverse=True,
            )[5:]:
                old.unlink()
        _atomic_json(target, payload)
        if head == 1:
            _atomic_json(legacy, payload)
    state.add_log(
        "warning",
        f"Review registration for head {head} transferred to Inbox by {state.current_session().username}; not applied to DSM inference",
    )
    return target
