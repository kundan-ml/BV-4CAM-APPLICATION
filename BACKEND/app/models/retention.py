"""Non-destructive retention eligibility preview contracts."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class RetentionDataset(BaseModel):
    dataset_id: str
    created_at: datetime
    last_inspected_at: datetime | None
    sample_count: int
    image_count: int
    result_count: int
    managed_bytes: int
    external_inputs_retained: bool


class RetentionPreview(BaseModel):
    mode: Literal["preview-only"] = "preview-only"
    older_than_days: int
    cutoff: datetime
    eligible: list[RetentionDataset]
    dataset_count: int
    managed_bytes: int
    warnings: list[str]
    invalid_catalogs: int
