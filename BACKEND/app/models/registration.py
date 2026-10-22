"""Registration data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class RegistrationRunRequest(BaseModel):
    dataset_id: str
    sample_id: str
    camera_head: int = Field(default=1, ge=1, le=64)


class RegistrationTransform(BaseModel):
    channel: str
    tx_px: float
    ty_px: float
    rotation_deg: float
    scale: float
    um_per_pixel: float


class RegistrationResult(BaseModel):
    camera_head: int
    dataset_id: str
    sample_id: str
    transforms: list[RegistrationTransform]
    created_at: datetime
    user: str
    calibration_status: str = "offline-estimate"
    note: str = "Offline estimate only. A measured registration procedure must be connected before production use."
