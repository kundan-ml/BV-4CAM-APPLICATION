"""Datasets data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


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
