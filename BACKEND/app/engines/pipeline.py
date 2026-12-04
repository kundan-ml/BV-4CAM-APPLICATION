"""Ordered, bounded model stages. Errors never become an accepted lens."""

import hashlib
import json
import time
from collections.abc import Mapping
from functools import lru_cache

from app.core.engine_workers import EngineLane, engine_workers
from app.engines.combined import CombinedEngine
from app.engines.registry import engines

ENGINE_NAMES = {
    "detection": "yolov8",
    "classification": "classification",
    "rule-based": "halcon",
}


def _filename(value: str) -> str:
    """A Windows-configured path must never leak when inspected on Linux."""
    return value.replace("\\", "/").rsplit("/", 1)[-1][:200]


@lru_cache(maxsize=12)
def _read_configuration_snapshot(
    stage: str, revision: tuple[str, int, int, int, int]
) -> dict[str, str]:
    """Fingerprint configuration, not a promise that model weights are loaded.

    Do not read/hash multi-gigabyte weights on the inspection critical path.
    The filename and configuration digest identify the selected configuration;
    they intentionally are not advertised as an artifact checksum. HALCON's
    native algorithm configuration is not exposed by this adapter, so report
    that limitation rather than inventing a revision.
    """
    from app.services.ml_settings import read_configuration

    snapshot = read_configuration(stage)
    config = snapshot.config.model_dump(mode="json")
    config.pop("python_executable", None)
    model = _filename(config["model_path"])
    config["model_path"] = model
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
    return {
        "configuration_state": "recorded",
        "configuration_sha256": hashlib.sha256(encoded).hexdigest(),
        "configured_model": model,
        "configured_device": str(config.get("device", "")),
        "configured_channels": ",".join(config.get("channels", [])),
    }


def _configuration_snapshot(stage: str) -> dict[str, str]:
    if stage == "rule-based":
        return {"configuration_state": "unavailable"}
    from app.services.ml_settings import configuration_path

    try:
        path = configuration_path(stage)
        stat = path.stat()
        # Only a cheap stat on unchanged frames, never open model weights.
        # Include inode/ctime so atomic configuration replacement invalidates
        # even when a platform preserves the same length/mtime.
        revision = (
            str(path),
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            stat.st_size,
            stat.st_ino,
        )
        return dict(_read_configuration_snapshot(stage, revision))
    except (OSError, ValueError):
        # Observability must not replace the engine's existing validation/error
        # path. Never put exception text/private paths in results or cache errors.
        return {"configuration_state": "unavailable"}


class PipelineEngine:
    version = "ordered-inspection-pipeline"

    def inspect_lens(self, images: Mapping[str, str]) -> dict:
        return self._inspect(images, partial=False)

    def inspect_available(self, images: Mapping[str, str]) -> dict:
        return self._inspect(images, partial=True)

    def _inspect(self, images: Mapping[str, str], *, partial: bool) -> dict:
        from app.services import system_state

        settings = system_state.SYSTEM_SETTINGS
        order = tuple(settings.inspection_pipeline or ())
        mode = settings.pipeline_execution
        if not order:
            raise ValueError("Select at least one inspection model")
        started = time.perf_counter()
        defects, statuses, executed = [], [], []
        measurements = {"pipeline_order": ",".join(order), "pipeline_execution": mode}
        snapshots = {stage: _configuration_snapshot(stage) for stage in order}
        # Keep trace measurements separate: individual engines cannot overwrite
        # the pipeline's authoritative execution/skip/timing records.
        trace = {
            f"{stage}_{key}": value
            for stage, snapshot in snapshots.items()
            for key, value in snapshot.items()
        }
        for stage in order:
            name = ENGINE_NAMES[stage]

            def invoke(name=name):
                engine = engines.get(name)
                result = (
                    engine.inspect_available(dict(images))
                    if partial and name != "halcon"
                    else engine.inspect_lens(dict(images))
                )
                # Native DSM JSON omits an engine field. Its already-used
                # adapter exposes the actual bridge version after inspection.
                if isinstance(result, dict) and not result.get("engine"):
                    version = getattr(engine, "version", None)
                    if isinstance(version, str):
                        return {**result, "engine": version}
                return result

            call = engine_workers.run(
                EngineLane.RULE_BASED if name == "halcon" else EngineLane.ML, invoke
            )
            result = call.value
            CombinedEngine._validate(result, stage)
            executed.append(stage)
            statuses.append(result["status"])
            for defect in result["defects"]:
                defects.append(
                    {
                        **defect,
                        **({"channel": None} if name == "halcon" else {}),
                        "source_engine": "rule-based" if name == "halcon" else "ml",
                    }
                )
            measurements.update(result.get("measurements", {}))
            trace.update(
                {
                    f"{stage}_execution": "executed",
                    f"{stage}_status": result["status"],
                    f"{stage}_ms": round(call.execution_ms, 3),
                    f"{stage}_queue_ms": round(call.queue_ms, 3),
                    f"{stage}_findings": len(result["defects"]),
                }
            )
            version = result.get("engine")
            if isinstance(version, str) and version:
                trace[f"{stage}_engine"] = _filename(version)
            reported = result.get("measurements", {})
            model_key = (
                "classification_model" if stage == "classification" else "ml_model"
            )
            model = reported.get(model_key) if stage != "rule-based" else None
            if isinstance(model, str) and model:
                trace[f"{stage}_model"] = _filename(model)
                configured = snapshots[stage].get("configured_model")
                if configured and _filename(model) != configured:
                    # Do not associate a config with a different reported model.
                    trace.pop(f"{stage}_configuration_sha256", None)
                    trace[f"{stage}_configuration_state"] = "model-mismatch"
            device_key = (
                "classification_device" if stage == "classification" else "ml_device"
            )
            device = reported.get(device_key) if stage != "rule-based" else None
            if isinstance(device, str) and device:
                trace[f"{stage}_device"] = device[:100]
            if stage == "rule-based":
                measurements.update(
                    rule_based_status=result["status"],
                    rule_based_ms=round(call.execution_ms, 3),
                    rule_queue_ms=round(call.queue_ms, 3),
                )
            if mode == "filter" and result["status"] == "NOK":
                break
        for stage in order[len(executed) :]:
            trace[f"{stage}_execution"] = "skipped"
            trace[f"{stage}_skip_reason"] = f"Stopped after {executed[-1]} returned NOK"
        for stage in order:
            for field in (
                "execution",
                "status",
                "ms",
                "queue_ms",
                "findings",
                "engine",
                "model",
                "device",
                "configuration_state",
                "configuration_sha256",
                "configured_model",
                "configured_device",
                "configured_channels",
                "skip_reason",
            ):
                # These keys belong to the orchestrator, not a branch's payload.
                # An earlier branch cannot fabricate a skipped branch's verdict.
                measurements.pop(f"{stage}_{field}", None)
        configuration = {
            "order": order,
            "execution": mode,
            "configurations": {
                stage: snapshots[stage].get("configuration_sha256", "unavailable")
                for stage in order
            },
        }
        measurements.update(
            {
                **trace,
                "pipeline_order": ",".join(order),
                "pipeline_execution": mode,
                "pipeline_executed": ",".join(executed),
                "pipeline_skipped": ",".join(order[len(executed) :]),
                "pipeline_wall_ms": round((time.perf_counter() - started) * 1000, 3),
                "pipeline_configuration_sha256": hashlib.sha256(
                    json.dumps(configuration, sort_keys=True).encode()
                ).hexdigest(),
            }
        )
        return {
            "status": "NOK"
            if "NOK" in statuses
            else "WARN"
            if "WARN" in statuses
            else "OK",
            "defects": defects,
            "measurements": measurements,
            "engine": self.version,
        }
