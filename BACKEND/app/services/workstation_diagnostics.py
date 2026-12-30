"""Bounded, allowlisted diagnostics without model loads or private-file exports.

Normal polling never starts workers, loads weights, probes a camera or creates
directories. Explicit storage validation may create and remove an empty probe
file, but only in existing configured destinations. The support ZIP is generated
in memory from typed counters: arbitrary logs, paths, configs and licences are
deliberately not collected.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import platform
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app.core.build_identity import BACKEND_API_VERSION
from app.core.config import settings
from app.core.engine_workers import engine_workers
from app.core.runtime_paths import config_file
from app.engines.classification_config import (
    CLASSIFICATION_WEIGHT_SUFFIXES,
    ClassificationConfig,
)
from app.engines.ml_config import ml_configuration_path, parse_ml_configuration
from app.hardware.station import hardware_summary
from app.models.diagnostics import (
    ApplicationDiagnostic,
    InferenceDiagnostic,
    ModelDiagnostic,
    ModelName,
    PipelineDiagnostic,
    RecordingDiagnostic,
    StorageDiagnostic,
    WorkstationDiagnostic,
)
from app.recording.queue import MAX_PENDING_LENSES
from app.services import system_state as state

_STARTED = time.monotonic()
_MAX_CONFIGURATION_BYTES = 1024 * 1024
_MODEL_ORDER: tuple[ModelName, ...] = (
    "detection",
    "classification",
    "rule-based",
)


def selected_pipeline() -> list[ModelName]:
    config = state.SYSTEM_SETTINGS
    if config.inspection_pipeline:
        return list(config.inspection_pipeline)
    learning: ModelName = (
        "classification" if config.ml_model_type == "classification" else "detection"
    )
    if config.inspection_model_type == "rule-based":
        return ["rule-based"]
    if config.inspection_model_type == "ml":
        return [learning]
    # Legacy 'both' executes parallel branches. This list is a display order,
    # not a claim that a sequential pipeline has been enabled.
    return ["rule-based", learning]


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError, AttributeError):
        return False


def model_diagnostic(model: ModelName, selected: bool) -> ModelDiagnostic:
    if model == "rule-based":
        # Reuse the already initialized bridge. Never construct or retry it here.
        from app.services.halcon_adapter import BRIDGE

        ready = getattr(BRIDGE, "version", "dsm-halcon-unavailable") not in {
            "dsm-halcon-unavailable",
            "unknown",
        } and not getattr(BRIDGE, "reason", None)
        return ModelDiagnostic(
            model=model,
            selected=selected,
            status="ready" if ready else "unavailable",
            configuration_valid=ready,
            runtime_available=ready,
            channels=["h", "d", "n", "p"],
            device="HALCON runtime",
            message=(
                "HALCON bridge initialization passed. Actual inspection still requires all four illuminations."
                if ready
                else "HALCON bridge unavailable. Check the runtime, bridge and authorised licence in workstation setup."
            ),
        )

    result = ModelDiagnostic(
        model=model,
        selected=selected,
        status="unavailable",
        configuration_valid=False,
        message="Model configuration is missing, unreadable or invalid. Review Configure model.",
    )
    path = (
        ml_configuration_path(seed=False, profile="tiled")
        if model == "detection" and state.SYSTEM_SETTINGS.detection_profile == "tiled"
        else ml_configuration_path(seed=False)
        if model == "detection"
        else config_file("classification-inspection.json")
    )
    try:
        if path.stat().st_size > _MAX_CONFIGURATION_BYTES:
            return result
        with path.open("rb") as source:
            data = source.read(_MAX_CONFIGURATION_BYTES + 1)
        if len(data) > _MAX_CONFIGURATION_BYTES:
            return result
        config = (
            parse_ml_configuration(path, data)
            if model == "detection"
            else ClassificationConfig.model_validate_json(data)
        )
        result.configuration_valid = True
        result.revision = hashlib.sha256(data).hexdigest()
        result.channels = list(config.channels)
        result.device = config.device
        expected = {".pt"} if model == "detection" else CLASSIFICATION_WEIGHT_SUFFIXES
        weights = config.weights_path()
        result.model_file_present = (
            weights.suffix.lower() in expected and weights.is_file()
        )
        if not result.model_file_present:
            result.message = (
                "Model file is missing or has the wrong format. Review Configure model."
            )
            return result
        if (
            isinstance(config, ClassificationConfig)
            and not config.class_mapping_confirmed
        ):
            result.message = (
                "Confirm the trained classification class mapping in Configure model."
            )
            return result
        if config.python_executable:
            if not Path(config.python_executable).expanduser().is_file():
                result.runtime_available = False
                result.message = "The selected model Python executable is unavailable."
                return result
            result.status = "unverified"
            result.message = (
                "Model file and configuration found. External Python dependencies are not probed; "
                "run a controlled test inspection to verify execution."
            )
            return result
        required = (
            ("ultralytics", "torch", "cv2")
            if model == "detection"
            else ("tensorflow", "PIL")
        )
        result.runtime_available = all(_module_available(name) for name in required)
        if not result.runtime_available:
            result.message = "Required model packages are unavailable in the backend Python environment."
            return result
        result.status = "ready"
        result.message = (
            "Configuration, model file and package discovery checks passed. "
            "Weights are loaded only by inspection; this is not an accuracy validation."
        )
    except (OSError, ValueError, RuntimeError):
        # Pydantic and OS errors can contain model filenames, credentials or
        # private class names. Emit fixed messages rather than arbitrary text.
        return result
    return result


def configured_storage() -> list[tuple[str, Path]]:
    # settings.storage_path creates directories; diagnostics must not do so.
    data = settings._resolve_path(settings.storage_root)
    output = (
        Path(state.SYSTEM_SETTINGS.output_directory).expanduser()
        if state.SYSTEM_SETTINGS.output_directory
        else data
    )
    if state.SYSTEM_SETTINGS.output_directory:
        recording = output / "Image Storage"
    else:
        recording = Path(state.IMAGE_FILTERS.storage_path).expanduser()
        if not recording.is_absolute():
            prefix = Path(settings.storage_root)
            if recording == Path("storage/optimization"):
                recording = Path("optimization")
            elif not prefix.is_absolute() and recording.is_relative_to(prefix):
                recording = recording.relative_to(prefix)
            recording = data / recording
    return [("data", data), ("output", output), ("recording", recording)]


def storage_diagnostic(
    purpose: str, path: Path, *, write_test: bool = False
) -> StorageDiagnostic:
    # Missing/offline targets are never probed through a parent: that could
    # disguise a disconnected volume as a healthy system-drive destination.
    result = StorageDiagnostic(
        purpose=purpose,
        path=str(path),
        exists=False,
        is_directory=False,
        writable=False,
        reserve_bytes=settings.storage_min_free_mb * 1024 * 1024,
        status="error",
        message="Configured destination is missing or unavailable. No fallback location is used.",
    )
    if not path.is_absolute():
        result.message = (
            "Configured destination must be an absolute path on the backend computer."
        )
        return result
    try:
        result.exists = path.exists()
        result.is_directory = path.is_dir()
        if not result.is_directory:
            if result.exists:
                result.message = "Configured destination is not a directory."
            return result
        usage = shutil.disk_usage(path)
        result.free_bytes = usage.free
        result.total_bytes = usage.total
        result.free_percent = round(usage.free / max(usage.total, 1) * 100, 2)
        result.writable = os.access(path, os.W_OK | os.X_OK)
        if write_test:
            result.write_tested = True
            with tempfile.TemporaryFile(prefix=".bv4cam-storage-check-", dir=path):
                pass
            result.writable = True
        if not result.writable:
            result.message = "Configured destination does not grant write permissions."
        elif usage.free <= result.reserve_bytes:
            result.message = "Free space is at or below the configured reserve. Free space before inspection."
        elif usage.free < max(result.reserve_bytes * 2, 1024**3):
            result.status = "warning"
            result.message = "Storage is writable but free space is low."
        else:
            result.status = "ready"
            result.message = (
                "Temporary-file write check passed."
                if write_test
                else "Disk and permission checks passed. Use Check storage to verify an actual write."
            )
    except OSError:
        result.writable = False
        result.status = "error"
        result.message = "Storage check failed. Check that the destination is connected and writable."
    return result


def storage_checks(*, write_test: bool = False) -> list[StorageDiagnostic]:
    return [
        storage_diagnostic(purpose, path, write_test=write_test)
        for purpose, path in configured_storage()
    ]


def recording_diagnostic() -> RecordingDiagnostic:
    runtime = state.STORAGE_RUNTIME
    result = RecordingDiagnostic(
        active=runtime.active,
        scheduled=bool(runtime.schedule_key),
        queue_available=True,
        pending_lenses=0,
        failed_lenses=0,
        queue_capacity=MAX_PENDING_LENSES,
        saved_lenses=runtime.saved_lenses,
        saved_images=runtime.saved_images,
        last_saved_at=runtime.last_saved_at,
    )
    queue_path = (
        settings._resolve_path(settings.storage_root) / "recording_queue.sqlite3"
    )
    if not queue_path.exists():
        return result
    try:
        # Never call pending_recordings(): it starts/retries a writer. Never
        # read queue payloads, paths, errors or result JSON into diagnostics.
        database = sqlite3.connect(
            queue_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25
        )
        try:
            for status, count in database.execute(
                "SELECT status,COUNT(*) FROM recording_tasks GROUP BY status"
            ):
                if status == "failed":
                    result.failed_lenses += count
                else:
                    result.pending_lenses += count
        finally:
            database.close()
    except (OSError, sqlite3.Error):
        result.queue_available = False
    return result


def _dependencies() -> dict[str, str]:
    versions = {}
    for name in ("fastapi", "uvicorn", "pydantic", "Pillow", "pypylon"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return versions


def snapshot() -> WorkstationDiagnostic:
    order = selected_pipeline()
    stages = [model_diagnostic(model, model in order) for model in _MODEL_ORDER]
    raw_workers = engine_workers.snapshot()
    inference = InferenceDiagnostic(
        active_frames=raw_workers["active_frames"],
        resetting=raw_workers["resetting"],
        cleanup_error=bool(raw_workers["cleanup_error"]),
        lanes=raw_workers["lanes"],
    )
    storage = storage_checks()
    recording = recording_diagnostic()
    warnings = []
    if inference.cleanup_error:
        warnings.append(
            "Engine cleanup was incomplete. Restart before further inspection."
        )
    if any(stage.selected and stage.status == "unavailable" for stage in stages):
        warnings.append("A selected inspection model is unavailable.")
    if any(stage.selected and stage.status == "unverified" for stage in stages):
        warnings.append(
            "External model environments need a controlled test inspection."
        )
    if any(item.status == "error" for item in storage):
        warnings.append("A configured storage destination needs attention.")
    if any(item.status == "warning" for item in storage):
        warnings.append("Storage free space is low.")
    if recording.failed_lenses:
        warnings.append(
            "Failed image saves remain queued. Inspect System Messages and correct the destination before retrying."
        )
    if not recording.queue_available:
        warnings.append("Recording queue could not be read; its state is unknown.")
    if recording.pending_lenses >= MAX_PENDING_LENSES * 0.8:
        warnings.append(
            "Recording backlog is approaching its limit. Check storage throughput."
        )
    if (
        state.SYSTEM_SETTINGS.inspection_pipeline is None
        and state.SYSTEM_SETTINGS.inspection_model_type == "both"
    ):
        warnings.append(
            "Legacy combined mode runs ML and HALCON in parallel; displayed stage order is not sequential."
        )
    return WorkstationDiagnostic(
        generated_at=datetime.now(timezone.utc),
        application=ApplicationDiagnostic(
            service=settings.app_name,
            backend_version=BACKEND_API_VERSION,
            python_version=platform.python_version(),
            platform=platform.system(),
            architecture=platform.machine(),
            uptime_seconds=round(time.monotonic() - _STARTED, 2),
            dependencies=_dependencies(),
        ),
        pipeline=PipelineDiagnostic(
            order=order,
            execution=state.SYSTEM_SETTINGS.pipeline_execution,
            ready=not inference.cleanup_error
            and all(stage.status == "ready" for stage in stages if stage.selected),
            stages=stages,
        ),
        inference=inference,
        recording=recording,
        storage=storage,
        hardware=hardware_summary(),
        warnings=warnings,
    )


def diagnostic_bundle(status: WorkstationDiagnostic) -> bytes:
    """Export only explicitly safe typed telemetry, not files from disk."""
    payload = status.model_dump(mode="json")
    # Replace the configured service name too: an operator can put private
    # workstation/customer data there. All other textual fields are fixed labels,
    # bounded versions or schema-controlled values.
    payload["application"]["service"] = "BV 4CAM inspection service"
    for location in payload["storage"]:
        location.pop("path")
    # ML 'device' is free text in the existing contract. Do not leak arbitrary
    # user-supplied configuration through a supposedly sanitized bundle.
    for stage in payload["pipeline"]["stages"]:
        if stage["device"] not in {"auto", "cpu", "0", "HALCON runtime", None}:
            stage["device"] = "custom-device"
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("diagnostics.json", json.dumps(payload, indent=2))
        archive.writestr(
            "README.txt",
            "BV 4CAM workstation diagnostics\n\n"
            "Contains allowlisted runtime counters, package versions, configuration readiness "
            "and storage health at capture time.\n"
            "Excludes logs, absolute paths, usernames, passwords, sessions, environment variables, "
            "private configuration, image data, model weights and licence contents.\n"
            "Readiness checks do not load ML models or certify inspection accuracy. "
            "External Python environments require a controlled test inspection.\n",
        )
    return memory.getvalue()
