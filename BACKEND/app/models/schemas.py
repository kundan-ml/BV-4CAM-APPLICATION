from __future__ import annotations
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator, model_validator

Role = Literal["NoUser", "Operator", "Tester", "Service", "Administrator", "Superuser"]
InspectionStatus = Literal["OK", "NOK", "WARN", "IDLE"]

class LocalPathRequest(BaseModel):
    path: str
    name: str | None = None

class ImageRecord(BaseModel):
    channel: str
    filename: str
    absolute_path: str
    relative_path: str

class FilenameMetadata(BaseModel):
    image_no: str | None = None
    machine: str | None = None
    code: str | None = None
    defect_label: str | None = None
    u_index: str | None = None
    event_id: str | None = None
    io_code: str | None = None
    tail_code: str | None = None

class SampleRecord(BaseModel):
    id: str
    position: int = 1
    wt_index: int = 1
    category: str
    base_name: str
    metadata: FilenameMetadata
    images: dict[str, ImageRecord]

class DatasetManifest(BaseModel):
    id: str
    name: str
    source_type: Literal["local-path", "upload", "zip-upload", "demo", "setup-upload"]
    source_path: str
    created_at: datetime
    sample_count: int
    image_count: int
    categories: dict[str, int]
    channels: dict[str, int]
    samples: list[SampleRecord] = Field(default_factory=list)

class DefectPrediction(BaseModel):
    name: str
    confidence: float
    bbox_xywh_norm: list[float] | None = None
    polygon_norm: list[list[float]] | None = None
    channel: str | None = None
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

class ModeRequest(BaseModel):
    mode: Literal["AUTO", "SETUP"]

class LoginRequest(BaseModel):
    username: str = "operator"
    password: str = ""

class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=48)
    password: str = Field(min_length=8, max_length=128)
    role: Literal["Operator", "Tester"] = "Operator"

class UserSession(BaseModel):
    username: str = "NoUser"
    role: Role = "NoUser"
    logged_in: bool = False

class SystemSettings(BaseModel):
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
    csv_memory_interval_minutes: int = Field(default=10, ge=1, le=1440)
    csv_memory_enabled: bool = True
    csv_retention_minutes: int = Field(default=10080, ge=0)
    camera_trigger_pulse_distance_ms: int = Field(default=150, ge=1)
    image_processing_timeout_ms: int = Field(default=2500, ge=1)
    channel_labels: dict[str, str] = Field(default_factory=lambda: {"h": "High Contrast", "d": "Dark Field"})
    image_format: Literal["BMP", "TIF"] = "BMP"
    manual_path: str = "Oklin3-Handbuch_V8.0_en.pdf"

    @field_validator("triggerbox_ip", "plc_ams_net_id")
    @classmethod
    def validate_controller_address(cls, value: str, info):
        value = value.strip()
        count = 6 if info.field_name == "plc_ams_net_id" else 4
        parts = value.split(".")
        if len(parts) != count or any(not part.isascii() or not part.isdigit() or len(part) > 3 or int(part) > 255 for part in parts):
            raise ValueError(f"{info.field_name} requires {count} numbers from 0 to 255")
        return value

    @field_validator("spc_image_path")
    @classmethod
    def validate_spc_path(cls, value: str):
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("SPC image path must not be empty")
        return value

class CameraSettings(BaseModel):
    camera_name: str = "Camera Head 1 / High Contrast"
    mac_address: str = "00:30:53:2C:5B:AB"
    exposure_us: int = Field(default=60, ge=28, le=10_000_000)
    black_level: int = Field(default=0, ge=0, le=600)
    gain: int = Field(default=0, ge=0, le=490)
    width: int = Field(default=2448, ge=1, le=2456)
    height: int = Field(default=2048, ge=1, le=2058)
    offset_x: int = Field(default=0, ge=0, le=2455)
    offset_y: int = Field(default=0, ge=0, le=2057)
    line_debouncer_time_us: int = Field(default=0, ge=0, le=100)
    pulse_width_us: int = Field(default=100, ge=0, le=200000)
    current_a: float = Field(default=0.45, ge=0, le=4)

class CameraSlot(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    head: int = Field(default=1, ge=1, le=4)
    channel: Literal["h", "d", "n", "f", "p"]
    display_name: str = Field(min_length=1, max_length=120)
    mac_address: str = Field(min_length=1, max_length=32)
    assigned: bool = True
    exposure_us: int = Field(default=60, ge=28, le=10_000_000)
    black_level: int = Field(default=0, ge=0, le=600)
    gain: int = Field(default=0, ge=0, le=490)
    width: int = Field(default=2448, ge=1, le=2456)
    height: int = Field(default=2048, ge=1, le=2058)
    offset_x: int = Field(default=0, ge=0, le=2455)
    offset_y: int = Field(default=0, ge=0, le=2057)
    line_debouncer_time_us: int = Field(default=0, ge=0, le=100)
    led_channel: int = Field(default=1, ge=1, le=16)
    pulse_width_us: int = Field(default=100, ge=0, le=200000)
    current_a: float = Field(default=0.45, ge=0, le=4, allow_inf_nan=False)

    @field_validator("id", "display_name")
    @classmethod
    def validate_camera_name(cls, value: str):
        value = value.strip()
        if not value:
            raise ValueError("Camera name and ID must not be empty")
        return value

    @field_validator("mac_address")
    @classmethod
    def validate_mac(cls, value: str):
        import re
        value = value.strip().upper()
        # Keep unassigned legacy slots loadable; assignment is checked on PUT.
        if value == "UNASSIGNED":
            return value
        if not re.fullmatch(r"(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}", value):
            raise ValueError("Camera MAC address must have six hexadecimal pairs")
        return value.replace("-", ":")

class CameraSystemConfig(BaseModel):
    head_count: int = 1
    cameras: list[CameraSlot] = Field(default_factory=lambda: [
        CameraSlot(id="cam-h", channel="h", display_name="High Contrast", mac_address="00:30:53:2C:5B:AB", led_channel=1),
        CameraSlot(id="cam-d", channel="d", display_name="Dark Field", mac_address="00:30:53:2C:5B:AC", led_channel=2),
        CameraSlot(id="cam-f", channel="f", display_name="Diffuse Bright Field", mac_address="UNASSIGNED", assigned=False, led_channel=3),
        CameraSlot(id="cam-p", channel="p", display_name="Phase Contrast", mac_address="UNASSIGNED", assigned=False, led_channel=4),
    ])

class RecurringStorageSettings(BaseModel):
    enabled: bool = False
    start_date: str = ""
    start_time: str = "00:00"
    interval_enabled: bool = False
    interval_minutes: int = Field(default=480, ge=1)
    pattern: Literal["daily", "weekly"] = "daily"
    every_n: int = Field(default=1, ge=1)
    weekdays: list[int] = Field(default_factory=lambda: [0,1,2,3,4])
    end_mode: Literal["never", "date", "events"] = "never"
    end_date: str = ""
    end_after_events: int = Field(default=10, ge=1)

    @model_validator(mode="after")
    def validate_schedule(self):
        from datetime import date, time
        if any(day < 0 or day > 6 for day in self.weekdays):
            raise ValueError("Weekdays must be from 0 (Monday) to 6 (Sunday)")
        if self.enabled:
            try:
                start = date.fromisoformat(self.start_date)
                if time.fromisoformat(self.start_time).tzinfo is not None:
                    raise ValueError("Use local server time without a timezone offset")
                if self.pattern == "weekly" and not self.weekdays:
                    raise ValueError("Select at least one weekday")
                if self.end_mode == "date" and date.fromisoformat(self.end_date) < start:
                    raise ValueError("End date cannot precede start date")
            except ValueError as error:
                raise ValueError(f"Invalid recurring storage schedule: {error}") from error
        return self

class ImageFilterSettings(BaseModel):
    positions: list[int] = Field(default_factory=lambda: list(range(1,17)))
    result_types: list[str] = Field(default_factory=lambda: ["OK", "NOK", "WARN"])
    error_classes: list[str] = Field(default_factory=list)
    storage_path: str = "./storage/optimization"
    image_count: int = Field(default=100, ge=1)
    storage_mode: Literal["total", "per-position", "per-error"] = "total"
    apply_to_display: bool = False
    storage_information: str = Field(default="Offline optimization run", max_length=50)
    recurring: RecurringStorageSettings = Field(default_factory=RecurringStorageSettings)

    @model_validator(mode="after")
    def validate_filters(self):
        if any(position < 1 or position > 64 for position in self.positions):
            raise ValueError("Image positions must be from 1 to 64")
        if any(result not in {"OK", "NOK", "WARN"} for result in self.result_types):
            raise ValueError("Unsupported inspection result filter")
        return self

class StorageRuntime(BaseModel):
    active: bool = False
    started_at: datetime | None = None
    saved_lenses: int = 0
    saved_images: int = 0
    event_count: int = 0
    position_counts: dict[str, int] = Field(default_factory=dict)
    error_counts: dict[str, int] = Field(default_factory=dict)
    last_saved_at: datetime | None = None
    reason: str = ""
    schedule_key: str = ""
    window_key: str = ""
    schedule_event_index: int = 0
    interval_index: int = 0
    window_saved_lenses: int = 0
    count_complete: bool = False
    pending_images: list[dict[str, str]] = Field(default_factory=list)

class FocusCheckRequest(BaseModel):
    dataset_id: str
    sample_id: str
    channel: str = "h"
    tab: Literal["general", "lens", "focus-resolution", "lighting"] = "general"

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
    limits: list[MetricLimit] = Field(default_factory=lambda: [
        MetricLimit(key="brightness", label="Brightness", optimum_min=110, optimum_max=180, acceptable_min=70, acceptable_max=220),
        MetricLimit(key="contrast", label="Contrast", optimum_min=20, optimum_max=90, acceptable_min=8, acceptable_max=120),
        MetricLimit(key="focus_score", label="Focus / Resolution", optimum_min=12, optimum_max=100, acceptable_min=7, acceptable_max=120),
        MetricLimit(key="middle_circle_resolution", label="Resolution middle circle", optimum_min=12, optimum_max=100, acceptable_min=7, acceptable_max=120),
        MetricLimit(key="vertical_cross_position", label="Vertical position of cross", optimum_min=-2, optimum_max=2, acceptable_min=-5, acceptable_max=5),
        MetricLimit(key="horizontal_cross_position", label="Horizontal position of cross", optimum_min=-2, optimum_max=2, acceptable_min=-5, acceptable_max=5),
        MetricLimit(key="focus_jig_center", label="Focus jig centre", optimum_min=0, optimum_max=2, acceptable_min=0, acceptable_max=5),
        MetricLimit(key="outer_circle_concentricity", label="Concentricity outer circle", optimum_min=0, optimum_max=2, acceptable_min=0, acceptable_max=4),
        MetricLimit(key="outer_circle_diameter", label="Diameter outer circle", optimum_min=96, optimum_max=104, acceptable_min=92, acceptable_max=108),
        MetricLimit(key="outer_ring_roundness", label="Roundness outer ring", optimum_min=0.96, optimum_max=1.0, acceptable_min=0.92, acceptable_max=1.0, min_role="Service"),
        MetricLimit(key="halo_concentricity", label="Concentricity halo pattern", optimum_min=0, optimum_max=2, acceptable_min=0, acceptable_max=4, min_role="Administrator"),
    ])

class SnapshotRequest(BaseModel):
    dataset_id: str
    sample_id: str
    channel: str = "h"

class RingBufferArchiveRequest(BaseModel):
    dataset_id: str
    wt_index: int

class RegistrationRunRequest(BaseModel):
    dataset_id: str
    sample_id: str
    camera_head: int = Field(default=1,ge=1,le=64)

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

class DataPackageRequest(BaseModel):
    dataset_id: str
    sample_id: str | None = None
    camera_head: int = 1

class ErrorClass(BaseModel):
    key: str
    label: str
    color: str
    symbol: str
    severity: str = "NOK"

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
    mode: Literal["offline", "simulated-hardware", "hardware-ready"]
    notes: str
