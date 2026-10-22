"""Storage data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class RecurringStorageSettings(BaseModel):
    enabled: bool = False
    start_date: str = ""
    start_time: str = "00:00"
    interval_enabled: bool = False
    interval_minutes: int = Field(default=480, ge=1)
    pattern: Literal["daily", "weekly"] = "daily"
    every_n: int = Field(default=1, ge=1)
    weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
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
                if (
                    self.end_mode == "date"
                    and date.fromisoformat(self.end_date) < start
                ):
                    raise ValueError("End date cannot precede start date")
            except ValueError as error:
                raise ValueError(
                    f"Invalid recurring storage schedule: {error}"
                ) from error
        return self


class ImageFilterSettings(BaseModel):
    positions: list[int] = Field(default_factory=lambda: list(range(1, 17)))
    result_types: list[str] = Field(default_factory=lambda: ["OK", "NOK", "WARN"])
    error_classes: list[str] = Field(default_factory=list)
    storage_path: str = "./storage/optimization"
    image_count: int = Field(default=100, ge=1)
    storage_mode: Literal["total", "per-position", "per-error"] = "total"
    apply_to_display: bool = False
    storage_information: str = Field(default="Offline optimization run", max_length=50)
    recurring: RecurringStorageSettings = Field(
        default_factory=RecurringStorageSettings
    )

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


class ErrorClass(BaseModel):
    key: str
    label: str
    color: str
    symbol: str
    severity: str = "NOK"
