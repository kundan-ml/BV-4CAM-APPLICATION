"""Durable metadata and result paths for batch inspections."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.core.config import settings
from app.core.identifiers import validate_dataset_id
from app.models.inspection import JobState
from app.persistence.database import connect_database


class BatchRun(BaseModel):
    job: JobState
    channels: list[str] | None = None
    lens_type: str = "AUTO"
    script: str | None = None
    profile: dict[str, str] | None = None
    kind: Literal["batch", "legacy"] = "batch"


def _directory() -> Path:
    return settings.storage_path / "results" / "runs"


def _database() -> Path:
    return _directory() / "runs.sqlite3"


def run_result_path(job_id: str) -> Path:
    return _directory() / f"{validate_dataset_id(job_id)}.jsonl"


def save_run(run: BatchRun) -> None:
    with connect_database(_database()) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS runs (job_id TEXT PRIMARY KEY, "
            "dataset_id TEXT NOT NULL, started_at TEXT NOT NULL, "
            "state_json TEXT NOT NULL)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS runs_by_dataset "
            "ON runs(dataset_id, started_at DESC, job_id DESC)"
        )
        db.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?) ON CONFLICT(job_id) "
            "DO UPDATE SET state_json=excluded.state_json",
            (
                run.job.id,
                run.job.dataset_id,
                run.job.started_at.isoformat(),
                run.model_dump_json(),
            ),
        )


def load_run(job_id: str) -> BatchRun | None:
    if not _database().is_file():
        return None
    with connect_database(_database()) as db:
        row = db.execute(
            "SELECT state_json FROM runs WHERE job_id=?", (job_id,)
        ).fetchone()
    return BatchRun.model_validate_json(row[0]) if row else None


def dataset_runs(dataset_id: str, limit: int | None = None) -> list[BatchRun]:
    if not _database().is_file():
        return []
    with connect_database(_database()) as db:
        rows = db.execute(
            "SELECT state_json FROM runs WHERE dataset_id=? "
            "ORDER BY started_at DESC, job_id DESC LIMIT ?",
            (dataset_id, -1 if limit is None else limit),
        ).fetchall()
    return [BatchRun.model_validate_json(row[0]) for row in rows]
