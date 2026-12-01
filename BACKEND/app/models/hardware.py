"""Offline station inventory; saved assignments are not connection claims."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Channel = Literal["h", "d", "n", "p"]


class CameraAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")
    name: str = Field(min_length=1, max_length=80)
    serial: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    channel: Channel = "n"
    head: int = Field(default=1, ge=1, le=4)
    enabled: bool = True


class PeripheralAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["plc", "lighting", "trigger"]
    address: str = Field(default="", max_length=120)
    protocol: str = Field(default="", max_length=80)
    enabled: bool = False


class HardwareConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cameras: list[CameraAssignment] = Field(default_factory=list, max_length=16)
    peripherals: list[PeripheralAssignment] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def unique_assignments(self):
        ids = [item.id for item in [*self.cameras, *self.peripherals]]
        if len(ids) != len(set(ids)):
            raise ValueError("Hardware IDs must be unique")
        enabled = [camera for camera in self.cameras if camera.enabled]
        serials = [camera.serial for camera in enabled]
        slots = [(camera.head, camera.channel) for camera in enabled]
        if len(serials) != len(set(serials)) or len(slots) != len(set(slots)):
            raise ValueError(
                "Assign each enabled camera serial and head/illumination only once"
            )
        return self


class CameraParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exposure_us: float | None = Field(
        default=None, gt=0, le=10_000_000, allow_inf_nan=False
    )
    gain: float | None = Field(default=None, ge=0, le=1000, allow_inf_nan=False)
    black_level: float | None = Field(default=None, allow_inf_nan=False)
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    offset_x: int | None = Field(default=None, ge=0)
    offset_y: int | None = Field(default=None, ge=0)
    line_debouncer_time_us: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    reverse_x: bool | None = None

    @model_validator(mode="after")
    def require_parameter(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("Provide at least one camera parameter")
        return self


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout_ms: int = Field(default=3000, ge=100, le=10000)


class CameraInspectionRequest(CaptureRequest):
    engine: Literal["ml", "station"] = "ml"


class HeadInspectionRequest(CameraInspectionRequest):
    engine: Literal["ml", "station"] = "station"


class ImageFrame(BaseModel):
    """Metadata only. Image bytes stay in the bounded camera service cache."""

    camera_id: str
    serial: str
    channel: Channel
    width: int
    height: int
    pixel_format: str
    captured_at: str
    sequence: int


class HeadCapture(BaseModel):
    """A complete commissioning set."""

    head: int
    capture_id: str
    acquisition_mode: Literal[
        "sequential-test-snapshot", "diffuse-triggered-test-snapshot"
    ] = "sequential-test-snapshot"
    capture_span_ms: float
    frames: list[ImageFrame]
