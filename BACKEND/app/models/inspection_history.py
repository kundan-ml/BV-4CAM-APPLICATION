"""Read-only, path-free search/report contracts over committed inspection data."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.identifiers import validate_dataset_id


class HistoryFilters(BaseModel):
    dataset_id: str | None = None
    status: Literal["OK", "NOK", "WARN"] | None = None
    defect: str | None = Field(default=None, max_length=120)
    engine: str | None = Field(default=None, max_length=120)
    since: datetime | None = None
    until: datetime | None = None
    wt_index: int | None = Field(default=None, ge=1)

    @field_validator("dataset_id")
    @classmethod
    def valid_identifier(cls, value: str | None) -> str | None:
        return validate_dataset_id(value) if value is not None else None

    @field_validator("defect", "engine")
    @classmethod
    def normalized_search(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if any(ord(character) < 32 for character in value):
                raise ValueError("Search text must not contain control characters")
        return value or None

    @field_validator("since", "until")
    @classmethod
    def aware_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("Include a timezone in history timestamps, for example Z")
        return value

    @model_validator(mode="after")
    def ordered_interval(self):
        if self.since and self.until and self.since > self.until:
            raise ValueError("The start time must be before the end time")
        return self


class HistoryItem(BaseModel):
    dataset_id: str
    sample_id: str
    created_at: datetime
    wt_index: int
    position: int
    status: Literal["OK", "NOK", "WARN"]
    defect_names: list[str]
    engines: list[str]
    elapsed_ms: float | None = Field(default=None, allow_inf_nan=False)


class HistorySummary(BaseModel):
    inspected: int
    ok: int
    nok: int
    warn: int
    defect_counts: dict[str, int]
    invalid_rows: int = 0
    pending_rows: int = 0
    unreadable_files: int = 0


class HistoryPage(BaseModel):
    items: list[HistoryItem]
    total: int
    limit: int
    offset: int
    summary: HistorySummary
