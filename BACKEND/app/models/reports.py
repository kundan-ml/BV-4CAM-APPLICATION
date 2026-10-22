"""Reports data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from pydantic import BaseModel


class DataPackageRequest(BaseModel):
    dataset_id: str
    sample_id: str | None = None
    camera_head: int = 1
