"""Additive workstation diagnostics; readiness never claims a model was loaded."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.models.system import PipelineExecution

ModelName = Literal["detection", "classification", "rule-based"]


class ApplicationDiagnostic(BaseModel):
    service: str
    backend_version: str
    python_version: str
    platform: str
    architecture: str
    uptime_seconds: float
    dependencies: dict[str, str] = Field(default_factory=dict)


class ModelDiagnostic(BaseModel):
    model: ModelName
    selected: bool
    status: Literal["ready", "unavailable", "unverified"]
    configuration_valid: bool
    model_file_present: bool | None = None
    runtime_available: bool | None = None
    loaded: bool | None = None
    channels: list[str] = Field(default_factory=list)
    device: str | None = None
    revision: str | None = None
    message: str


class PipelineDiagnostic(BaseModel):
    order: list[ModelName]
    execution: PipelineExecution
    ready: bool
    stages: list[ModelDiagnostic]


class WorkerLaneDiagnostic(BaseModel):
    workers: int
    capacity: int
    submitted: int
    completed: int
    failed: int
    running: int
    queued: int
    waiting: int
    last_execution_ms: float
    last_queue_ms: float


class InferenceDiagnostic(BaseModel):
    active_frames: int
    resetting: bool
    cleanup_error: bool
    lanes: dict[str, WorkerLaneDiagnostic]


class RecordingDiagnostic(BaseModel):
    active: bool
    scheduled: bool
    queue_available: bool
    pending_lenses: int
    failed_lenses: int
    queue_capacity: int
    saved_lenses: int
    saved_images: int
    last_saved_at: datetime | None


class StorageDiagnostic(BaseModel):
    purpose: Literal["data", "output", "recording"]
    path: str
    exists: bool
    is_directory: bool
    writable: bool
    write_tested: bool = False
    free_bytes: int | None = None
    total_bytes: int | None = None
    free_percent: float | None = None
    reserve_bytes: int
    status: Literal["ready", "warning", "error"]
    message: str


class HardwareDiagnostic(BaseModel):
    camera_connections: int
    production_trigger_ready: bool
    acquisition_mode: str


class WorkstationDiagnostic(BaseModel):
    generated_at: datetime
    application: ApplicationDiagnostic
    pipeline: PipelineDiagnostic
    inference: InferenceDiagnostic
    recording: RecordingDiagnostic
    storage: list[StorageDiagnostic]
    hardware: HardwareDiagnostic
    warnings: list[str] = Field(default_factory=list)


class StorageValidation(BaseModel):
    checked_at: datetime
    storage: list[StorageDiagnostic]


class RecordingRetry(BaseModel):
    retried_lenses: int
    pending_lenses: int
    failed_lenses: int
