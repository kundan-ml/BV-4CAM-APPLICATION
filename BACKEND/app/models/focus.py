"""Focus data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.models.common import Role


class FocusCheckRequest(BaseModel):
    dataset_id: str
    sample_id: str
    channel: str = "h"
    tab: Literal["general", "lens", "focus-resolution", "lighting"] = "general"


class LiveFocusRequest(BaseModel):
    camera_id: str | None = Field(default=None, max_length=48)
    tab: Literal["general", "lens", "focus-resolution", "lighting"] = "general"
    timeout_ms: int = Field(default=3000, ge=100, le=10000)


class MetricLimit(BaseModel):
    key: str
    label: str
    optimum_min: float
    optimum_max: float
    acceptable_min: float
    acceptable_max: float
    min_role: Role = "NoUser"
    enabled: bool = True


class FocusConfig(BaseModel):
    # Optional channel-specific overrides retain compatibility with global limits.
    channel_limits: dict[str, list[MetricLimit]] = Field(default_factory=dict)
    limits: list[MetricLimit] = Field(
        default_factory=lambda: [
            MetricLimit(
                key="brightness",
                label="Brightness",
                optimum_min=110,
                optimum_max=180,
                acceptable_min=70,
                acceptable_max=220,
            ),
            MetricLimit(
                key="contrast",
                label="Contrast",
                optimum_min=20,
                optimum_max=90,
                acceptable_min=8,
                acceptable_max=120,
            ),
            MetricLimit(
                key="focus_score",
                label="Focus / Resolution",
                optimum_min=12,
                optimum_max=100,
                acceptable_min=7,
                acceptable_max=120,
            ),
            MetricLimit(
                key="middle_circle_resolution",
                label="Resolution middle circle",
                optimum_min=12,
                optimum_max=100,
                acceptable_min=7,
                acceptable_max=120,
            ),
            MetricLimit(
                key="vertical_cross_position",
                label="Vertical position of cross",
                optimum_min=-2,
                optimum_max=2,
                acceptable_min=-5,
                acceptable_max=5,
            ),
            MetricLimit(
                key="horizontal_cross_position",
                label="Horizontal position of cross",
                optimum_min=-2,
                optimum_max=2,
                acceptable_min=-5,
                acceptable_max=5,
            ),
            MetricLimit(
                key="focus_jig_center",
                label="Focus jig centre",
                optimum_min=0,
                optimum_max=2,
                acceptable_min=0,
                acceptable_max=5,
            ),
            MetricLimit(
                key="outer_circle_concentricity",
                label="Concentricity outer circle",
                optimum_min=0,
                optimum_max=2,
                acceptable_min=0,
                acceptable_max=4,
            ),
            MetricLimit(
                key="outer_circle_diameter",
                label="Diameter outer circle",
                optimum_min=96,
                optimum_max=104,
                acceptable_min=92,
                acceptable_max=108,
            ),
            MetricLimit(
                key="outer_ring_roundness",
                label="Roundness outer ring",
                optimum_min=0.96,
                optimum_max=1.0,
                acceptable_min=0.92,
                acceptable_max=1.0,
                min_role="Service",
            ),
            MetricLimit(
                key="halo_concentricity",
                label="Concentricity halo pattern",
                optimum_min=0,
                optimum_max=2,
                acceptable_min=0,
                acceptable_max=4,
                min_role="Administrator",
            ),
        ]
    )
