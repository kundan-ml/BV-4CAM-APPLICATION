"""Measured offline image checks, separate from unavailable hardware-jig outputs."""
from __future__ import annotations
import math
from PIL import Image, ImageFilter, ImageStat
from app.models.schemas import FocusConfig, MetricLimit
from app.core.roles import ROLE_RANK

TAB_KEYS = {
    "general": ("brightness", "contrast"),
    "lens": ("brightness", "outer_circle_concentricity", "outer_circle_diameter", "outer_ring_roundness", "focus_score"),
    "focus-resolution": ("middle_circle_resolution", "vertical_cross_position", "horizontal_cross_position", "focus_jig_center", "focus_score"),
    "lighting": ("brightness", "halo_concentricity", "outer_circle_concentricity", "outer_circle_diameter"),
}
UNAVAILABLE_REASON = "Not reported: the calibrated ImageComparingTool HALCON procedure is not connected."


def validate_config(config: FocusConfig) -> None:
    for channel, limits in [("global", config.limits), *config.channel_limits.items()]:
        if channel not in {"global", "h", "d", "n", "p"}:
            raise ValueError(f"Unknown focus channel: {channel}")
        seen = set()
        for limit in limits:
            if not limit.key.strip() or limit.key in seen:
                raise ValueError(f"Duplicate or empty focus metric in {channel}: {limit.key}")
            seen.add(limit.key)
            values = (limit.acceptable_min, limit.optimum_min, limit.optimum_max, limit.acceptable_max)
            if not all(math.isfinite(value) for value in values) or list(values) != sorted(values):
                raise ValueError(f"Invalid limits for {channel}/{limit.key}: acceptable min ≤ optimum min ≤ optimum max ≤ acceptable max is required")


def limits_for(config: FocusConfig, channel: str) -> list[MetricLimit]:
    overrides = {item.key: item for item in config.channel_limits.get(channel, [])}
    values = [overrides.pop(item.key, item) for item in config.limits]
    return values + list(overrides.values())


def configuration_payload(config: FocusConfig) -> dict:
    payload = config.model_dump()
    try:
        validate_config(config)
        payload.update(valid=True, validation_error=None)
    except ValueError as error:
        payload.update(valid=False, validation_error=str(error))
    payload.update(tabs={key: list(values) for key, values in TAB_KEYS.items()}, engine="offline-image-check",
        calibrated_halcon_available=False,
        note="Brightness, contrast and image sharpness are measured offline. Calibrated lens and hardware-jig geometry is unavailable.")
    return payload


def image_metrics(path: str) -> dict[str, float]:
    with Image.open(path) as source:
        gray = source.convert("I").point(lambda value: value / 256).convert("L") if source.mode.startswith("I;16") or source.mode == "I" else source.convert("L")
        gray.thumbnail((512, 512))
        stats = ImageStat.Stat(gray)
        edges=gray.filter(ImageFilter.FIND_EDGES)
        # FIND_EDGES leaves the outer source pixels untouched. Exclude them so
        # a uniform image does not acquire a false sharpness score from its border.
        sharpness = ImageStat.Stat(edges.crop((1,1,edges.width-1,edges.height-1))).stddev[0] if edges.width>2 and edges.height>2 else 0.0
    return {"brightness": round(float(stats.mean[0]), 2), "contrast": round(float(stats.stddev[0]), 2), "focus_score": round(float(sharpness), 2)}


def evaluate(path: str, channel: str, tab: str, config: FocusConfig, role: str = "NoUser", include_hidden: bool = False) -> dict:
    validate_config(config)
    measured = image_metrics(path)
    items = []
    for limit in limits_for(config, channel):
        if limit.key not in TAB_KEYS[tab] or not limit.enabled:
            continue
        if not include_hidden and ROLE_RANK.get(role, 0) < ROLE_RANK.get(limit.min_role, 0):
            continue
        value = measured.get(limit.key)
        status = "unavailable" if value is None else "green" if limit.optimum_min <= value <= limit.optimum_max else "yellow" if limit.acceptable_min <= value <= limit.acceptable_max else "red"
        items.append({"key": limit.key, "label": limit.label, "value": value, "status": status,
            "optimum": [limit.optimum_min, limit.optimum_max], "acceptable": [limit.acceptable_min, limit.acceptable_max],
            "reason": UNAVAILABLE_REASON if value is None else "Offline image sharpness estimate, not calibrated jig resolution." if limit.key == "focus_score" else None,
            "min_role": limit.min_role})
    statuses = {item["status"] for item in items}
    overall = "red" if "red" in statuses else "yellow" if "yellow" in statuses else "unavailable" if "unavailable" in statuses or not items else "green"
    return {"tab": tab, "channel": channel, "metrics": items, "status": overall,
        "raw": {key: measured.get(key) for key in TAB_KEYS[tab]}, "engine": "offline-image-check",
        "calibrated_halcon_available": False, "note": configuration_payload(config)["note"]}
