from __future__ import annotations

import ctypes
import json
import os
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.models.schemas import ChannelInspection, DefectPrediction, SampleRecord


class NativeDsmHalconBridge:
    """Native boundary for the DSM four-camera HDevelop inspection procedure."""

    def __init__(self, library_path: str):
        self._dll_directories = []
        self.path = str(Path(library_path).expanduser().resolve())
        architecture = settings.halcon_arch.strip() or os.environ.get("HALCONARCH") or ("x64-win64" if os.name == "nt" else "x64-linux")
        os.environ["HALCONARCH"] = architecture
        if settings.halcon_root_path is not None:
            halcon_root = str(settings.halcon_root_path)
            os.environ["HALCONROOT"] = halcon_root
            if os.name == "nt":
                for folder in (Path(halcon_root) / "bin" / architecture, Path(halcon_root) / "lib" / architecture):
                    self._add_dll_directory(folder)
        if os.name == "nt":
            self._add_dll_directory(Path(self.path).parent)
        if settings.license_path is not None:
            os.environ["HALCON_LICENSE_FILE"] = str(settings.license_path)
        if settings.algorithm_path is not None:
            os.environ["DSM_ALGO_DIR"] = str(settings.algorithm_path)
        if not Path(self.path).is_file():
            raise RuntimeError(f"HALCON bridge library does not exist: {self.path}")
        if os.name == "nt" and Path(self.path).suffix.lower() != ".dll":
            raise RuntimeError(
                "Windows requires lens_halcon_dsm_bridge.dll; rebuild HALCON-EXPORT "
                "on Windows and update HALCON_BRIDGE_LIB."
            )
        self.lib = ctypes.CDLL(self.path)
        try:
            inspect = self.lib.inspect_lens_quad_json
        except AttributeError as exc:
            raise RuntimeError(
                "The configured library uses the obsolete single-image bridge. "
                "Build the DSM four-camera bridge with inspect_lens_quad_json()."
            ) from exc
        inspect.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_int,
        ]
        inspect.restype = ctypes.c_int
        self._inspect = inspect
        self.lib.bridge_version.argtypes = []
        self.lib.bridge_version.restype = ctypes.c_char_p
        self.lib.bridge_health_json.argtypes = [ctypes.c_char_p, ctypes.c_int]
        self.lib.bridge_health_json.restype = ctypes.c_int
        health_output = ctypes.create_string_buffer(16 * 1024)
        health_rc = self.lib.bridge_health_json(health_output, len(health_output))
        if health_rc != 0:
            raise RuntimeError(f"HALCON health check failed with bridge error {health_rc}")
        health = json.loads(health_output.value.decode("utf-8"))
        if not health.get("ready"):
            raise RuntimeError(str(health.get("error", "HALCON runtime is not ready")))

    def _add_dll_directory(self, folder: Path) -> None:
        if folder.is_dir():
            os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"
            if hasattr(os, "add_dll_directory"):
                # Keep directory handles alive for subsequent delayed loads.
                self._dll_directories.append(os.add_dll_directory(str(folder)))

    @property
    def version(self) -> str:
        raw = self.lib.bridge_version()
        return raw.decode() if raw else "dsm-halcon-native"

    def inspect_lens(self, images: dict[str, str]) -> dict[str, Any]:
        missing = [channel for channel in ("h", "d", "n", "p") if channel not in images]
        if missing:
            raise RuntimeError(
                "DSM inspection requires all four camera images; missing channels: "
                + ", ".join(missing)
            )
        output = ctypes.create_string_buffer(1024 * 1024)
        rc = self._inspect(
            images["h"].encode(), images["d"].encode(),
            images["n"].encode(), images["p"].encode(),
            output, len(output),
        )
        if rc != 0:
            raise RuntimeError(f"DSM HALCON bridge error {rc}")
        result = json.loads(output.value.decode("utf-8"))
        if result.get("error"):
            raise RuntimeError(str(result["error"]))
        return result


class UnavailableHalconBridge:
    version = "dsm-halcon-unavailable"

    def __init__(self, reason: str):
        self.reason = reason

    def inspect_lens(self, images: dict[str, str]) -> dict[str, Any]:
        raise RuntimeError(self.reason)


def build_bridge() -> NativeDsmHalconBridge | UnavailableHalconBridge:
    library = settings.halcon_bridge_path
    if library is None:
        return UnavailableHalconBridge(
            "Real DSM HALCON inference is not configured. Build HALCON-EXPORT with "
            "BUILD_DSM_HALCON=ON and set HALCON_BRIDGE_LIB to liblens_halcon_dsm_bridge.so."
        )
    try:
        return NativeDsmHalconBridge(str(library))
    except Exception as exc:
        return UnavailableHalconBridge(f"Unable to load the DSM HALCON bridge: {exc}")


BRIDGE = build_bridge()


CHANNELS = ("h", "d", "n", "p")


class _NativeDefect(DefectPrediction):
    name: str = Field(min_length=1)
    confidence: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)


class _NativeFrameResult(BaseModel):
    status: Literal["OK", "NOK", "WARN"]
    defects: list[_NativeDefect]
    measurements: dict[str, float | int | str] = Field(default_factory=dict)


def inspect_frame_paths(images: dict[str, str]) -> dict[str, Any]:
    """One lens, four paths, one real bridge call; never infer an OK fallback."""
    missing = [channel for channel in CHANNELS if channel not in images]
    if missing:
        raise ValueError("DSM inspection requires all four illuminations; missing: " + ", ".join(missing))
    paths = {channel: images[channel] for channel in CHANNELS}
    for channel, path in paths.items():
        if not Path(path).is_file():
            raise ValueError(f"The {channel} illumination image does not exist: {path}")
    raw = BRIDGE.inspect_lens(paths)
    if not isinstance(raw, dict):
        raise ValueError("HALCON returned an invalid frame result")
    if raw.get("error"):
        raise RuntimeError(str(raw["error"]))
    if not isinstance(raw.get("defects"), list):
        raise ValueError("HALCON frame result must include a defects list")
    # Validate the native contract without discarding extra native fields or
    # inventing detections. Validation errors fail the inspection, not pass it.
    _NativeFrameResult.model_validate(raw)
    return raw


def inspect_sample(sample: SampleRecord, channels: list[str] | None = None) -> list[ChannelInspection]:
    requested = {item.lower() for item in channels} if channels else None
    if requested is not None and requested.difference(CHANNELS):
        raise ValueError("Unknown illumination channel(s): " + ", ".join(sorted(requested.difference(CHANNELS))))
    selected_channels = [
        channel for channel in CHANNELS
        if channel in sample.images and (requested is None or channel in requested)
    ]
    image_paths = {channel: record.absolute_path for channel, record in sample.images.items()}
    started = time.perf_counter()
    raw = inspect_frame_paths(image_paths)
    elapsed = (time.perf_counter() - started) * 1000
    status = raw["status"]
    raw_defects = raw["defects"]

    def predictions_for(channel: str) -> list[DefectPrediction]:
        predictions = []
        for defect in raw_defects:
            defect_channel = defect.get("channel")
            # A requested channel controls returned camera rows, not which
            # HALCON checks run. Retain every defect exactly once, even if its
            # original source channel is outside the requested output views.
            owner = defect_channel if defect_channel in selected_channels else selected_channels[0]
            if channel != owner:
                continue
            predictions.append(DefectPrediction(
                name=defect.get("name", "Unknown HALCON defect"),
                confidence=float(defect.get("confidence", 1.0)),
                bbox_xywh_norm=defect.get("bbox_xywh_norm"),
                polygon_norm=defect.get("polygon_norm"),
                # DSM returns registered overlay geometry rather than a source
                # camera identifier. Keep it channel-neutral so the same real
                # region remains visible while the operator switches views.
                channel=defect_channel,
                severity=defect.get("severity", "major"),
                tolerance=defect.get("tolerance", "AT"),
                size_px=defect.get("size_px"),
                position_text=defect.get("position_text"),
                overlay_color=defect.get("overlay_color"),
            ))
        return predictions

    return [ChannelInspection(
        channel=channel,
        image_path=sample.images[channel].absolute_path,
        status=status,
        defects=predictions_for(channel),
        measurements=raw.get("measurements", {}),
        engine=BRIDGE.version,
        elapsed_ms=round(elapsed, 3),
    ) for channel in selected_channels]
