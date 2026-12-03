"""Read persisted engine selection without importing a native or ML runtime."""

import json

from app.core.runtime_paths import resolve_runtime_path


def saved_inspection_settings(config) -> dict:
    try:
        root = (
            resolve_runtime_path(config.storage_root)
            if hasattr(config, "storage_root")
            else config.storage_path
        )
        settings = json.loads(
            (root / "system_settings.json").read_text(encoding="utf-8")
        )
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}  # Never bypass a required native check on invalid settings.


def ml_only(config) -> bool:
    saved = saved_inspection_settings(config)
    pipeline = saved.get("inspection_pipeline")
    if pipeline is not None:
        return (
            isinstance(pipeline, list)
            and 1 <= len(pipeline) <= 2
            and all(
                isinstance(item, str) and item in {"detection", "classification"}
                for item in pipeline
            )
            and len(set(pipeline)) == len(pipeline)
        )
    return saved.get("inspection_model_type") == "ml"
