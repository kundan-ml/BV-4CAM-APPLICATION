"""History data contracts; field definitions remain backward-compatible."""

from __future__ import annotations

from pydantic import BaseModel


class LensSnapshotRequest(BaseModel):
    dataset_id: str
    sample_id: str


class SnapshotRequest(LensSnapshotRequest):
    channel: str = "h"


class RingBufferArchiveRequest(BaseModel):
    dataset_id: str
    wt_index: int
