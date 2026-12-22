"""Transactional queue upgrades, preserving old pending requests and counters."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.recording.export import RecordingRequest


def initialize_queue_database(db: sqlite3.Connection, path: Path) -> None:
    runs = {row[1] for row in db.execute("PRAGMA table_info(recording_runs)")}
    tasks = {row[1] for row in db.execute("PRAGMA table_info(recording_tasks)")}
    missing_runs = {"baseline", "capture_key"} - runs if runs else set()
    missing_tasks = {"position", "defect_keys", "images"} - tasks if tasks else set()
    if missing_runs or missing_tasks:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        # SQLite's backup API includes committed WAL pages; copying the main
        # file alone could lose the very queued frames we must preserve.
        backup = path.with_name(f"{path.stem}.pre-v2-{stamp}{path.suffix}")
        destination = sqlite3.connect(backup)
        try:
            db.backup(destination)
        finally:
            destination.close()

    db.execute("BEGIN IMMEDIATE")
    db.execute(
        "CREATE TABLE IF NOT EXISTS recording_runs "
        "(key TEXT PRIMARY KEY, counts TEXT NOT NULL, sequence INTEGER NOT NULL, "
        "baseline TEXT NOT NULL, capture_key TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS recording_tasks "
        "(id INTEGER PRIMARY KEY AUTOINCREMENT, run_key TEXT NOT NULL, "
        "payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', error TEXT, "
        "position TEXT NOT NULL, defect_keys TEXT NOT NULL, images INTEGER NOT NULL, raw_target TEXT)"
    )
    if tasks and "raw_target" not in tasks:
        db.execute("ALTER TABLE recording_tasks ADD COLUMN raw_target TEXT")
    for column in sorted(missing_runs):
        db.execute(f"ALTER TABLE recording_runs ADD COLUMN {column} TEXT")
    for column in sorted(missing_tasks):
        kind = "INTEGER" if column == "images" else "TEXT"
        db.execute(f"ALTER TABLE recording_tasks ADD COLUMN {column} {kind}")

    if missing_runs:
        for key, encoded in db.execute(
            "SELECT key,counts FROM recording_runs"
        ).fetchall():
            counts = json.loads(encoded)
            # Early queues predated the separate cumulative counter. Preserve
            # their recorded totals instead of recounting completed requests.
            counts.setdefault("total_lenses", counts["lenses"])
            db.execute(
                "UPDATE recording_runs SET counts=? WHERE key=?",
                (json.dumps(counts), key),
            )
            if "baseline" in missing_runs:
                db.execute(
                    "UPDATE recording_runs SET baseline=? WHERE key=?",
                    (json.dumps(counts), key),
                )
            if "capture_key" in missing_runs:
                db.execute(
                    "UPDATE recording_runs SET capture_key=? WHERE key=?",
                    (key.split(":", 1)[0], key),
                )
    if missing_tasks:
        for identifier, payload in db.execute(
            "SELECT id,payload FROM recording_tasks"
        ).fetchall():
            request = RecordingRequest.model_validate_json(payload)
            db.execute(
                "UPDATE recording_tasks SET position=?,defect_keys=?,images=? WHERE id=?",
                (
                    str(request.sample.position),
                    json.dumps(request.defect_keys),
                    len(request.sample.images),
                    identifier,
                ),
            )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recording_tasks_run ON recording_tasks(run_key)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recording_runs_capture ON recording_runs(capture_key)"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS recording_tasks_raw_target "
        "ON recording_tasks(raw_target) WHERE raw_target IS NOT NULL"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recording_tasks_pending ON recording_tasks(status,id)"
    )
    db.execute("PRAGMA user_version=3")
    # Restart is the only automatic retry boundary, not a tight disk-error loop.
    db.execute("UPDATE recording_tasks SET status='pending', error=NULL")
