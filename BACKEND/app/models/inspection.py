"""Inspection data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class DefectPrediction(BaseModel):
    source_engine: Literal["rule-based", "ml"] | None = None
    class_outcome: Literal["OK", "NOK"] | None = None
    name: str
    confidence: float
    applied_threshold: float | None = None
    bbox_xywh_norm: list[float] | None = None
    polygon_norm: list[list[float]] | None = None
    channel: str | None = None
    overlay_channels: list[Literal["h", "p"]] | None = None
    severity: Literal["minor", "major", "critical"] = "major"
    tolerance: Literal["IT", "AT"] = "AT"
    size_px: float | None = None
    position_text: str | None = None
    overlay_color: str | None = None


class ChannelInspection(BaseModel):
    channel: str
    image_path: str
    status: Literal["OK", "NOK", "WARN"]
    defects: list[DefectPrediction]
    measurements: dict[str, float | int | str] = Field(default_factory=dict)
    engine: str
    elapsed_ms: float


class SampleInspection(BaseModel):
    dataset_id: str
    sample_id: str
    position: int
    wt_index: int
    category: str
    status: Literal["OK", "NOK", "WARN"]
    expected_label: str | None = None
    channels: list[ChannelInspection]
    defects: list[DefectPrediction]
    created_at: datetime


class RunInspectionRequest(BaseModel):
    channels: list[str] | None = None
    max_samples: int | None = Field(default=None, ge=1)
    delay_ms: int | None = Field(default=None, ge=0, le=5000)
    lens_type: Literal["SPH", "TOR", "MFL", "AUTO", "DSM BV"] = "AUTO"
    script: str | None = None

    @field_validator("channels")
    @classmethod
    def validate_channels(cls, channels: list[str] | None) -> list[str] | None:
        if channels is None:
            return None
        normalized = [channel.lower() for channel in channels]
        unknown = sorted(set(normalized).difference({"h", "d", "n", "p"}))
        if unknown:
            raise ValueError("Unknown illumination channel(s): " + ", ".join(unknown))
        return normalized


class JobState(BaseModel):
    id: str
    dataset_id: str
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    total: int
    completed: int
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    current_sample_id: str | None = None
    results_path: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
