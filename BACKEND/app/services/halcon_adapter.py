from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.engine_workers import EngineLane, engine_workers
from app.engines.classification import ClassificationEngine
from app.engines.combined import CombinedEngine
from app.engines.halcon import HalconEngine
from app.engines.halcon_process import HalconWorkerBridge
from app.engines.native_halcon import NativeDsmHalconBridge as NativeDsmHalconBridge
from app.engines.native_halcon import UnavailableHalconBridge
from app.engines.registry import engines
from app.engines.selection import selected_ml_engine
from app.engines.yolov8 import YoloV8Engine
from app.models.datasets import SampleRecord
from app.models.inspection import ChannelInspection, DefectPrediction
from app.services import system_state as state


def build_bridge() -> HalconWorkerBridge | UnavailableHalconBridge:
    library = settings.halcon_bridge_path
    if library is None:
        return UnavailableHalconBridge(
            "Real DSM HALCON inference is not configured. Build HALCON-EXPORT with "
            "BUILD_DSM_HALCON=ON and set HALCON_BRIDGE_LIB to liblens_halcon_dsm_bridge.so."
        )
    try:
        return HalconWorkerBridge(str(library))
    except Exception as exc:
        return UnavailableHalconBridge(f"Unable to load the DSM HALCON bridge: {exc}")


BRIDGE = build_bridge()
engines.register("halcon", lambda: HalconEngine(lambda: BRIDGE))
engines.register("yolov8", YoloV8Engine)
engines.register("classification", ClassificationEngine)
engines.register("both", CombinedEngine)


def close_native_bridge() -> None:
    close = getattr(BRIDGE, "close", None)
    if close is not None:
        close()


CHANNELS = ("h", "d", "n", "p")


class _NativeDefect(DefectPrediction):
    name: str = Field(min_length=1)
    confidence: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)


class _NativeFrameResult(BaseModel):
    status: Literal["OK", "NOK", "WARN"]
    defects: list[_NativeDefect]
    measurements: dict[str, float | int | str] = Field(default_factory=dict)


def inspect_frame_paths(
    images: dict[str, str], *, engine_name: str | None = None
) -> dict[str, Any]:
    """One lens, four paths, one real bridge call; never infer an OK fallback."""
    missing = [channel for channel in CHANNELS if channel not in images]
    if missing:
        raise ValueError(
            "DSM inspection requires all four illuminations; missing: "
            + ", ".join(missing)
        )
    paths = {channel: images[channel] for channel in CHANNELS}
    for channel, path in paths.items():
        if not Path(path).is_file():
            raise ValueError(f"The {channel} illumination image does not exist: {path}")
    selected = (
        engine_name
        or {"rule-based": "halcon", "ml": selected_ml_engine(), "both": "both"}[
            state.SYSTEM_SETTINGS.inspection_model_type
        ]
    )
    if selected == "both":
        # CombinedEngine coordinates the two dedicated engine lanes itself.
        raw = engines.get(selected).inspect_lens(paths)
    else:
        lane = EngineLane.RULE_BASED if selected == "halcon" else EngineLane.ML
        raw = engine_workers.run(
            lane, lambda: engines.get(selected).inspect_lens(paths)
        ).value
    if not isinstance(raw, dict):
        raise ValueError("Inspection engine returned an invalid frame result")
    if raw.get("error"):
        raise RuntimeError(str(raw["error"]))
    if not isinstance(raw.get("defects"), list):
        raise ValueError("Inspection engine frame result must include a defects list")
    # Validate the native contract without discarding extra native fields or
    # inventing detections. Validation errors fail the inspection, not pass it.
    _NativeFrameResult.model_validate(raw)
    return raw


def inspect_sample(
    sample: SampleRecord, channels: list[str] | None = None
) -> list[ChannelInspection]:
    requested = {item.lower() for item in channels} if channels else None
    if requested is not None and requested.difference(CHANNELS):
        raise ValueError(
            "Unknown illumination channel(s): "
            + ", ".join(sorted(requested.difference(CHANNELS)))
        )
    selected_channels = [
        channel
        for channel in CHANNELS
        if channel in sample.images and (requested is None or channel in requested)
    ]
    image_paths = {
        channel: record.absolute_path for channel, record in sample.images.items()
    }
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
            owner = (
                defect_channel
                if defect_channel in selected_channels
                else selected_channels[0]
            )
            if channel != owner:
                continue
            predictions.append(
                DefectPrediction(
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
                    source_engine=defect.get("source_engine"),
                )
            )
        return predictions

    return [
        ChannelInspection(
            channel=channel,
            image_path=sample.images[channel].absolute_path,
            status=status,
            defects=predictions_for(channel),
            measurements=raw.get("measurements", {}),
            engine=raw.get("engine", BRIDGE.version),
            elapsed_ms=round(elapsed, 3),
        )
        for channel in selected_channels
    ]
