"""Versioned metadata backup manifests and non-destructive validation previews."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MetadataBackupFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=240)
    bytes: int = Field(ge=0, le=64 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class MetadataBackupManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["bv4cam-metadata-backup-v1"] = "bv4cam-metadata-backup-v1"
    created_at: datetime
    includes_images: Literal[False] = False
    files: list[MetadataBackupFile] = Field(min_length=1, max_length=2047)


class MetadataBackupPreview(BaseModel):
    valid: Literal[True] = True
    format: Literal["bv4cam-metadata-backup-v1"] = "bv4cam-metadata-backup-v1"
    created_at: datetime
    file_count: int
    total_bytes: int
    contains_accounts: bool
    contains_history: bool
    restorable: Literal[False] = False
    exclusions: list[str]
    warnings: list[str]
