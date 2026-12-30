"""System data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.engines.ml_config import DetectionProfile
from app.models.common import Role

PipelineExecution = Literal["all", "filter", "parallel"]


class ModeRequest(BaseModel):
    mode: Literal["AUTO", "SETUP"]


class SystemSettings(BaseModel):
    inspection_model_type: Literal["rule-based", "ml", "both"] = "rule-based"
    ml_model_type: Literal["detection", "classification"] = "detection"
    inspection_pipeline: (
        list[Literal["detection", "classification", "rule-based"]] | None
    ) = Field(default=None, min_length=1, max_length=3)
    detection_profile: DetectionProfile = "standard"
    pipeline_execution: PipelineExecution = "all"
    defect_overlay_overlap: Literal["show-both", "prefer-last"] = "show-both"

    @field_validator("inspection_pipeline")
    @classmethod
    def unique_pipeline(cls, value):
        if value is not None and len(value) != len(set(value)):
            raise ValueError("Select each inspection model only once")
        return value

    @model_validator(mode="after")
    def compatible_pipeline_selection(self):
        if self.inspection_pipeline:
            ml = [item for item in self.inspection_pipeline if item != "rule-based"]
            self.inspection_model_type = (
                "both"
                if ml and "rule-based" in self.inspection_pipeline
                else "ml"
                if ml
                else "rule-based"
            )
            if ml:
                self.ml_model_type = ml[0]
        return self

    station_name: str = "Station 2"
    line_name: str = "GDL6BV2"
    installation_name: str = "Lens Inspection Lab"
    station_index: int = 2
    wt_capacity: int = Field(default=16, ge=1, le=64)
    high_cavity_module_index: int | None = None
    role: Role = "Administrator"
    triggerbox_ip: str = "192.168.10.40"
    plc_ams_net_id: str = "5.1.204.160.1.1"
    plc_port: int = Field(default=801, ge=1, le=65535)
    autologoff_minutes: int = Field(default=30, ge=1, le=120)
    spc_image_path: str = "./storage/spc"
    output_directory: str = Field(default="", max_length=2048)
    csv_memory_interval_minutes: int = Field(default=10, ge=1, le=1440)
    csv_memory_enabled: bool = True
    csv_retention_minutes: int = Field(default=10080, ge=0)
    camera_trigger_pulse_distance_ms: int = Field(default=150, ge=1)
    image_processing_timeout_ms: int = Field(default=2500, ge=1)
    channel_labels: dict[str, str] = Field(
        default_factory=lambda: {"h": "High Contrast", "d": "Dark Field"}
    )
    image_format: Literal["BMP", "TIF"] = "BMP"
    manual_path: str = "Oklin3-Handbuch_V8.0_en.pdf"

    @field_validator("triggerbox_ip", "plc_ams_net_id")
    @classmethod
    def validate_controller_address(cls, value: str, info):
        value = value.strip()
        count = 6 if info.field_name == "plc_ams_net_id" else 4
        parts = value.split(".")
        if len(parts) != count or any(
            not part.isascii() or not part.isdigit() or len(part) > 3 or int(part) > 255
            for part in parts
        ):
            raise ValueError(
                f"{info.field_name} requires {count} numbers from 0 to 255"
            )
        return value

    @field_validator("spc_image_path")
    @classmethod
    def validate_spc_path(cls, value: str):
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("SPC image path must not be empty")
        return value

    @field_validator("output_directory")
    @classmethod
    def validate_output_path_text(cls, value: str):
        if "\x00" in value:
            raise ValueError("Storage location contains an invalid character")
        return value.strip()


class VersionInfo(BaseModel):
    software_version: str
    parameter_versions: dict[str, str]
    library_version: str
    machine_learning_active: bool
    ml_model_id: str
    smart_cuvette_memory_active: bool
    last_registration: str
    lookup_table: str


class FeatureCapability(BaseModel):
    id: str
    title: str
    implemented: bool
    mode: Literal["offline", "simulated-hardware", "hardware-ready", "local-pylon"]
    notes: str
