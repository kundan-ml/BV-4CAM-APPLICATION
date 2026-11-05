"""Both engines inspect the same lens; either failure makes the lens NOK."""

from __future__ import annotations

import time
from collections.abc import Mapping

from app.engines.registry import engines
from app.engines.selection import selected_ml_engine


class CombinedEngine:
    version = "combined-rule-ml"

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        started = time.perf_counter()
        rule = engines.get("halcon").inspect_lens(dict(images))
        self._validate(rule, "Rule-based")
        rule_ms = (time.perf_counter() - started) * 1000
        ml = engines.get(selected_ml_engine()).inspect_lens(dict(images))
        self._validate(ml, "ML")
        statuses = {rule["status"], ml["status"]}
        return {
            "status": "NOK"
            if "NOK" in statuses
            else "WARN"
            if "WARN" in statuses
            else "OK",
            "defects": [
                {**defect, "channel": None, "source_engine": "rule-based"}
                for defect in rule["defects"]
            ]
            + ml["defects"],
            "engine": self.version,
            "measurements": {
                **rule.get("measurements", {}),
                **ml.get("measurements", {}),
                "rule_based_status": rule["status"],
                "ml_status": ml["status"],
                "rule_based_ms": round(rule_ms, 3),
            },
        }

    @staticmethod
    def _validate(result, engine: str):
        if (
            not isinstance(result, dict)
            or result.get("status") not in {"OK", "NOK", "WARN"}
            or not isinstance(result.get("defects"), list)
            or result.get("error")
        ):
            raise ValueError(
                f"{engine} engine did not return a valid inspection result"
            )
