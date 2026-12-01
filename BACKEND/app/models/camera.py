"""Camera data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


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
    reverse_x: bool = False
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
    cameras: list[CameraSlot] = Field(
        default_factory=lambda: [
            CameraSlot(
                id="cam-h",
                channel="h",
                display_name="High Contrast",
                mac_address="00:30:53:2C:5B:AB",
                led_channel=1,
            ),
            CameraSlot(
                id="cam-d",
                channel="d",
                display_name="Dark Field",
                mac_address="00:30:53:2C:5B:AC",
                led_channel=2,
            ),
            CameraSlot(
                id="cam-f",
                channel="f",
                display_name="Diffuse Bright Field",
                mac_address="UNASSIGNED",
                assigned=False,
                led_channel=3,
            ),
            CameraSlot(
                id="cam-p",
                channel="p",
                display_name="Phase Contrast",
                mac_address="UNASSIGNED",
                assigned=False,
                led_channel=4,
            ),
        ]
    )
