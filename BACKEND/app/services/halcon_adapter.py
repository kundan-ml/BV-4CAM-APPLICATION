from __future__ import annotations

import logging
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
from app.engines.pipeline import PipelineEngine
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
        logging.getLogger(__name__).error(
            "Unable to load the DSM HALCON bridge: %s", exc
        )
        return UnavailableHalconBridge(f"Unable to load the DSM HALCON bridge: {exc}")


BRIDGE = build_bridge()
engines.register("halcon", lambda: HalconEngine(lambda: BRIDGE))
engines.register("yolov8", YoloV8Engine)
engines.register("classification", ClassificationEngine)
engines.register("both", CombinedEngine)
engines.register("pipeline", PipelineEngine)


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


def _selected_engine(engine_name: str | None) -> str:
    return (
        engine_name
        or ("pipeline" if state.SYSTEM_SETTINGS.inspection_pipeline else None)
        or {"rule-based": "halcon", "ml": selected_ml_engine(), "both": "both"}[
            state.SYSTEM_SETTINGS.inspection_model_type
        ]
    )


def selected_detection_configuration():
    from app.engines.ml_config import load_ml_config

    selected = _selected_engine(None)
    configured = state.SYSTEM_SETTINGS
    if (
        selected == "yolov8"
        or selected == "both"
        and configured.ml_model_type == "detection"
        or selected == "pipeline"
        and "detection" in (configured.inspection_pipeline or ())
    ):
        return (
            load_ml_config("tiled")
            if configured.detection_profile == "tiled"
            else load_ml_config()
        )
    return None


def paired_detection_configuration():
    config = selected_detection_configuration()
    return config if config is not None and config.paired_illuminations else None


def validate_paired_frame_filenames(filenames: dict[str, str]) -> None:
    """An external frame upload must identify both views of the same capture."""
    from app.engines.ml_config import PAIRED_ILLUMINATIONS
    from app.utils.filename_parser import parse_inspection_filename

    config = paired_detection_configuration()
    if config is None:
        return
    config.validate_required_pair(filenames)
    capture_ids = set()
    for channel in PAIRED_ILLUMINATIONS:
        name = filenames[channel].replace("\\", "/").rsplit("/", 1)[-1]
        base, identified_channel, _ = parse_inspection_filename(name)
        if channel != identified_channel:
            raise ValueError(
                "Paired upload filenames must identify ILL #1 (h) and #4 (p)"
            )
        capture_ids.add(base.casefold())
    if len(capture_ids) != 1:
        raise ValueError("Paired illuminations have different capture identifiers")


def preload_paired_detection() -> None:
    try:
        config = selected_detection_configuration()
        if config is not None:
            engine_workers.run(
                EngineLane.ML, lambda: engines.get("yolov8").prepare(config)
            )
    except Exception as error:
        # Keep Settings reachable. An unavailable engine still fails inspection.
        state.add_log("error", f"Detection startup check failed: {error}")


def inspection_input_profile() -> tuple[set[str], dict[str, str]]:
    from app.services.ml_settings import read_configuration, runtime_model_type

    selected = _selected_engine(None)
    settings_snapshot = state.SYSTEM_SETTINGS
    stages = (
        settings_snapshot.inspection_pipeline or []
        if selected == "pipeline"
        else ["rule-based", settings_snapshot.ml_model_type]
        if selected == "both"
        else [{"halcon": "rule-based", "yolov8": "detection"}.get(selected, selected)]
    )
    profile = {
        "stages": ",".join(stages),
        "execution": settings_snapshot.pipeline_execution,
    }
    required: set[str] = set()
    for stage in stages:
        if stage == "rule-based":
            required.update(CHANNELS)
        else:
            model = read_configuration(
                runtime_model_type(stage, settings_snapshot.detection_profile)
            )
            profile[stage] = model.revision
            required.update(model.config.channels)
    return required, profile


def validate_inspection_inputs(
    samples: list[SampleRecord], required: set[str], requested: list[str] | None
) -> None:
    if not samples:
        raise ValueError("This dataset has no supported inspection images.")
    expected = required.union(requested or ())
    examples = []
    count = 0
    for sample in samples:
        missing = sorted(expected.difference(sample.images))
        unknown = set(sample.images).difference(CHANNELS)
        if not missing and not unknown:
            continue
        count += 1
        if len(examples) == 3:
            continue
        details = []
        if missing:
            details.append(
                "missing " + ", ".join(channel.upper() for channel in missing)
            )
        if unknown:
            details.append("unidentified illumination suffix")
        filename = (
            next(iter(sample.images.values())).relative_path
            if sample.images
            else sample.base_name
        )
        examples.append(f"{filename} ({'; '.join(details)})")
    if count:
        raise ValueError(
            f"{count} of {len(samples)} lenses have invalid illumination sets for "
            "the selected models. " + "; ".join(examples)
        )


def inspect_frame_paths(
    images: dict[str, str],
    *,
    engine_name: str | None = None,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """One lens, actual paths, one engine transaction; never substitute cameras."""
    selected = _selected_engine(engine_name)
    unknown = set(images).difference(CHANNELS)
    if not images or unknown:
        raise ValueError("Provide at least one recognized illumination (h, d, n or p)")
    missing = [channel for channel in CHANNELS if channel not in images]
    ml_only_pipeline = selected == "pipeline" and "rule-based" not in (
        state.SYSTEM_SETTINGS.inspection_pipeline or []
    )
    partial_ml = allow_partial and (
        selected in {"yolov8", "classification"} or ml_only_pipeline
    )
    if (
        missing
        and selected not in {"yolov8", "classification"}
        and not ml_only_pipeline
    ):
        raise ValueError(
            "DSM inspection requires all four illuminations; missing: "
            + ", ".join(missing)
        )
    paths = {channel: images[channel] for channel in CHANNELS if channel in images}
    for channel, path in paths.items():
        if not Path(path).is_file():
            raise ValueError(f"The {channel} illumination image does not exist: {path}")
    if selected in {"both", "pipeline"}:
        # The composite engines coordinate their dedicated lanes themselves.
        engine = engines.get(selected)
        raw = (
            engine.inspect_available(paths)
            if partial_ml
            else engine.inspect_lens(paths)
        )
    else:
        lane = {
            "halcon": EngineLane.RULE_BASED,
            "classification": EngineLane.CLASSIFICATION,
        }.get(selected, EngineLane.ML)

        def execute():
            engine = engines.get(selected)
            return (
                engine.inspect_available(paths)
                if partial_ml
                else engine.inspect_lens(paths)
            )

        raw = engine_workers.run(lane, execute).value
    if not isinstance(raw, dict):
        raise ValueError("Inspection engine returned an invalid frame result")
    if raw.get("error"):
        raise RuntimeError(str(raw["error"]))
    if not isinstance(raw.get("defects"), list):
        raise ValueError("Inspection engine frame result must include a defects list")
    # Validate the native contract without discarding extra native fields or
    # inventing detections. Validation errors fail the inspection, not pass it.
    _NativeFrameResult.model_validate(raw)
    if allow_partial or missing:
        raw = {
            **raw,
            "measurements": {
                **raw.get("measurements", {}),
                "inspection_scope": "available-illumination-test"
                if missing
                else "four-illumination-test",
                "inspected_channels": ",".join(paths),
                "unavailable_channels": ",".join(missing),
            },
        }
    return raw


def inspect_sample(
    sample: SampleRecord,
    channels: list[str] | None = None,
    *,
    engine_name: str | None = None,
    allow_partial: bool = False,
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
    if engine_name is None and not allow_partial:
        raw = inspect_frame_paths(image_paths)
    else:
        raw = inspect_frame_paths(
            image_paths, engine_name=engine_name, allow_partial=allow_partial
        )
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
                    applied_threshold=defect.get("applied_threshold"),
                    bbox_xywh_norm=defect.get("bbox_xywh_norm"),
                    polygon_norm=defect.get("polygon_norm"),
                    # DSM returns registered overlay geometry rather than a source
                    # camera identifier. Keep it channel-neutral so the same real
                    # region remains visible while the operator switches views.
                    channel=defect_channel,
                    overlay_channels=defect.get("overlay_channels"),
                    severity=defect.get("severity", "major"),
                    tolerance=defect.get("tolerance", "AT"),
                    size_px=defect.get("size_px"),
                    position_text=defect.get("position_text"),
                    overlay_color=defect.get("overlay_color"),
                    source_engine=defect.get("source_engine"),
                    class_outcome=defect.get("class_outcome"),
                )
            )
        return predictions

    from app.services.inspection_provenance import result_measurements

    measurements = {
        **raw.get("measurements", {}),
        **result_measurements(_selected_engine(engine_name), raw),
    }
    return [
        ChannelInspection(
            channel=channel,
            image_path=sample.images[channel].absolute_path,
            status=status,
            defects=predictions_for(channel),
            measurements=measurements,
            engine=raw.get("engine", BRIDGE.version),
            elapsed_ms=round(elapsed, 3),
        )
        for channel in selected_channels
    ]
