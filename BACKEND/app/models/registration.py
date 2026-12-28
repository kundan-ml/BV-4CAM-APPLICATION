"""Registration data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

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


RegistrationMethod = Literal["global", "optical"]
RegistrationChannel = Literal["h", "d", "n", "p"]


class CalibrationRequest(RegistrationRunRequest):
    method: RegistrationMethod = "optical"


class CalibrationChannel(BaseModel):
    channel: RegistrationChannel
    model: str
    detected_boxes: int
    matched_boxes: int
    held_out_boxes: int
    before_rmse_px: float | None = None
    held_out_rmse_px: float | None = None
    held_out_p95_px: float | None = None
    held_out_max_px: float | None = None
    held_out_edges_rmse_px: float | None = None
    fitted_rmse_px: float | None = None
    dx_px: float
    dy_px: float
    rotation_deg: float
    scale_x: float
    scale_y: float
    matrix: list[list[float]]
    optical_parameters: list[float] = Field(default_factory=list)


class CameraCalibration(BaseModel):
    run_id: str
    camera_head: int
    dataset_id: str
    sample_id: str
    created_at: datetime
    user: str
    method: RegistrationMethod
    calibration_status: Literal["measured-grid"] = "measured-grid"
    reference: Literal["h"] = "h"
    width: int
    height: int
    channels: list[CalibrationChannel]
    camera_serials: dict[str, str] = Field(default_factory=dict)


class VerificationMeasurement(BaseModel):
    channel: RegistrationChannel
    matched_boxes: int
    rmse_px: float
    max_px: float


class LiveRegistrationVerification(BaseModel):
    run_id: str
    captured_at: str
    measurements: list[VerificationMeasurement]
