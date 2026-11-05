"""Durable overflow for terminal job metadata and manual/live baselines.

This is not the inspection result source of truth: JSONL APIs are unchanged.
The archive belongs to the results directory so admin history clearing removes
it too. Connections are short-lived, including on Windows. No model/image data
is loaded into memory just to resolve an old job's status.
"""

from __future__ import annotations

import json

from app.core.config import settings
from app.models.inspection import JobState
from app.persistence.database import connect_database


def _path():
    return settings.storage_path / "results" / "job_archive.sqlite3"


def archive_jobs(records: list[tuple[JobState, list[dict]]]) -> None:
    if not records:
        return
    with connect_database(_path()) as connection:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS completed_jobs ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
            "job_id TEXT NOT NULL UNIQUE, dataset_id TEXT NOT NULL, "
            "state_json TEXT NOT NULL, results_json TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS completed_jobs_dataset "
            "ON completed_jobs(dataset_id, sequence DESC)"
        )
        connection.executemany(
            "INSERT INTO completed_jobs(job_id,dataset_id,state_json,results_json) "
            "VALUES (?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET "
            "state_json=excluded.state_json, results_json=excluded.results_json",
            (
                (
                    job.id,
                    job.dataset_id,
                    job.model_dump_json(),
                    json.dumps(rows, ensure_ascii=False, separators=(",", ":")),
                )
                for job, rows in records
            ),
        )


def archived_job(job_id: str) -> JobState | None:
    if not _path().exists():
        return None
    with connect_database(_path()) as connection:
        row = connection.execute(
            "SELECT state_json FROM completed_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
    return JobState.model_validate_json(row[0]) if row is not None else None


def cancel_archived_job(job_id: str) -> JobState | None:
    if not _path().exists():
        return None
    with connect_database(_path()) as connection:
        row = connection.execute(
            "SELECT state_json FROM completed_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        job = JobState.model_validate_json(row[0])
        job.status = "cancelled"
        # Preserve this particular run's rows, not a newer dataset baseline.
        connection.execute(
            "UPDATE completed_jobs SET state_json=? WHERE job_id=?",
            (job.model_dump_json(), job_id),
        )
    return job


def archived_baseline(dataset_id: str) -> list[dict] | None:
    if not _path().exists():
        return None
    with connect_database(_path()) as connection:
        row = connection.execute(
            "SELECT results_json FROM completed_jobs WHERE dataset_id=? "
            "ORDER BY sequence DESC LIMIT 1",
            (dataset_id,),
        ).fetchone()
    return json.loads(row[0]) if row is not None else None
