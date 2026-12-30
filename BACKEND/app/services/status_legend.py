from __future__ import annotations

import json
import re
from pathlib import Path

from app.core.runtime_paths import config_file, ensure_config_file
from app.persistence.files import replace_bytes

STATUS_LEGEND_PATH = ensure_config_file("status-symbol-legend.json")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
DETECTION_CLASS_NAMES = {
    "AB": "Air bubble",
    "CS": "Cuvette scratch",
    "DC": "Dirty cuvette",
    "FL": "Folder Lens",
    "TM": "Toric mark",
}


def legend_revision() -> tuple:
    from app.engines.ml_config import DETECTION_INI, TILED_DETECTION_INI
    from app.engines.selection import active_detection_profile

    sources = (
        STATUS_LEGEND_PATH,
        config_file(DETECTION_INI),
        config_file(TILED_DETECTION_INI),
        config_file("ml-inspection.json"),
        config_file("classification-inspection.json"),
    )

    def signature(path: Path) -> tuple:
        try:
            metadata = path.stat()
            return (
                path,
                metadata.st_mtime_ns,
                metadata.st_ctime_ns,
                metadata.st_size,
                metadata.st_ino,
            )
        except OSError:
            return (path,)

    return (active_detection_profile(), *(signature(path) for path in sources))


def get_status_legend() -> dict[str, object]:
    """Read the operator-editable symbols used throughout the inspection UI."""
    try:
        payload = json.loads(STATUS_LEGEND_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "statuses": [],
            "defects": [],
            "fallback_defect": {
                "key": "other",
                "label": "Other defect",
                "color": "#f46d43",
                "symbol": "!",
            },
        }
    if not isinstance(payload, dict):
        return {"statuses": [], "defects": []}
    statuses = payload.get("statuses", [])
    fallback = payload.get("fallback_defect")
    if isinstance(fallback, dict) and fallback.get("color_from_status"):
        source_key = str(fallback["color_from_status"])
        source = next(
            (
                item
                for item in statuses
                if isinstance(item, dict) and item.get("key") == source_key
            ),
            None,
        )
        if source and source.get("color"):
            fallback["color"] = source["color"]
    # Merge trained detection codes into the legend and retain saved icons and colors.
    from app.engines.ml_config import load_ml_config
    from app.engines.selection import active_detection_profile

    try:
        config = (
            load_ml_config("tiled")
            if active_detection_profile() == "tiled"
            else load_ml_config()
        )
        known = {
            item.get("key"): item
            for item in payload.get("defects", [])
            if isinstance(item, dict)
        }
        for code in config.class_order:
            key = f"ml-{code.lower()}"
            fail = code in config.fail_classes
            outcome = "NOK" if fail else "OK"
            class_name = DETECTION_CLASS_NAMES.get(code)
            label = f"{code} · {class_name}" if class_name else f"ML · {code}"
            if key not in known:
                payload.setdefault("defects", []).append(
                    {
                        "key": key,
                        "label": label,
                        "match_terms": [f"ML:{code}"],
                        "color": "#ff5252" if fail else "#35d982",
                        "symbol": code[:3],
                        "outcome": outcome,
                    }
                )
            else:
                known[key]["outcome"] = outcome
                if class_name:
                    known[key]["label"] = label
    except (OSError, ValueError):
        pass  # Invalid ML config must not remove an otherwise working legend.
    from app.engines.classification_config import load_classification_config

    try:
        config = load_classification_config()
        if not config.class_mapping_confirmed:
            return payload
        known = {
            item.get("key")
            for item in payload.get("defects", [])
            if isinstance(item, dict)
        }
        for category in config.classes:
            key = f"classification-{category.code.lower()}"
            if key not in known:
                payload.setdefault("defects", []).append(
                    {
                        "key": key,
                        "label": category.label,
                        "match_terms": [f"Classification:{category.label}"],
                        "symbol": category.code,
                        "outcome": category.outcome,
                        "color": "#35d982" if category.outcome == "OK" else "#ff5252",
                    }
                )
    except (OSError, ValueError):
        pass
    return payload


def update_status_legend(payload: dict[str, object]) -> dict[str, object]:
    """Save only presentation fields; keep HALCON match terms and keys intact."""
    current = get_status_legend()
    for collection in ("statuses", "defects"):
        changes = payload.get(collection, [])
        if not isinstance(changes, list):
            raise ValueError(f"{collection} must be a list")
        known = {item["key"]: item for item in current.get(collection, [])}
        for change in changes:
            if not isinstance(change, dict) or change.get("key") not in known:
                raise ValueError(f"Unknown {collection} key")
            item = known[change["key"]]
            color, symbol = (
                change.get("color", item["color"]),
                change.get("symbol", item["symbol"]),
            )
            if not isinstance(color, str) or not HEX_COLOR.fullmatch(color):
                raise ValueError("Color must be a six-digit hex value")
            if not isinstance(symbol, str) or not 1 <= len(symbol) <= 3:
                raise ValueError("Symbol must contain one to three characters")
            item["color"], item["symbol"] = color, symbol
            if collection == "defects" and "outcome" in change:
                outcome = change["outcome"]
                if outcome not in ("OK", "NOK"):
                    raise ValueError("Defect outcome must be OK or NOK")
                item["outcome"] = outcome
    if isinstance(current.get("fallback_defect"), dict):
        current["fallback_defect"]["color"] = next(
            item["color"] for item in current["statuses"] if item["key"] == "NOK"
        )
    replace_bytes(
        STATUS_LEGEND_PATH,
        (json.dumps(current, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    return current
