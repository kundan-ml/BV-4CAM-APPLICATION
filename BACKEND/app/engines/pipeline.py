"""Ordered, bounded model stages. Errors never become an accepted lens."""

import time
from collections.abc import Mapping

from app.core.engine_workers import EngineLane, engine_workers
from app.engines.combined import CombinedEngine
from app.engines.registry import engines

ENGINE_NAMES = {
    "detection": "yolov8",
    "classification": "classification",
    "rule-based": "halcon",
}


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
        for stage in order:
            name = ENGINE_NAMES[stage]

            def invoke(name=name):
                engine = engines.get(name)
                return (
                    engine.inspect_available(dict(images))
                    if partial and name != "halcon"
                    else engine.inspect_lens(dict(images))
                )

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
            measurements.update(
                {
                    f"{stage}_status": result["status"],
                    f"{stage}_ms": round(call.execution_ms, 3),
                    f"{stage}_queue_ms": round(call.queue_ms, 3),
                }
            )
            if stage == "rule-based":
                measurements.update(
                    rule_based_status=result["status"],
                    rule_based_ms=round(call.execution_ms, 3),
                    rule_queue_ms=round(call.queue_ms, 3),
                )
            if mode == "filter" and result["status"] == "NOK":
                break
        measurements.update(
            {
                "pipeline_order": ",".join(order),
                "pipeline_execution": mode,
                "pipeline_executed": ",".join(executed),
                "pipeline_skipped": ",".join(order[len(executed) :]),
                "pipeline_wall_ms": round((time.perf_counter() - started) * 1000, 3),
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
