"""A bounded, durable FIFO with one low-priority image-export thread.

Only paths/result metadata are queued, never decoded image arrays. SQLite
transactions are short; no queue/state lock is held during image I/O. Slow
exports therefore cannot occupy the inference or result-commit executor.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path

from app.recording.export import (
    InspectionImages,
    OriginalImages,
    RecordingRequest,
    export_inspection_images,
    export_lens,
    forget_export_names,
)
from app.recording.schema import initialize_queue_database
from app.services.output_storage import save_image_set

logger = logging.getLogger(__name__)
MAX_PENDING_LENSES = 2048
INSPECTION_EXPORT_RUN_KEY = "inspection-class-images"


def lower_writer_priority() -> None:
    """Lower ONLY this thread, never the API/HALCON process or its affinity."""
    try:
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentThread.restype = ctypes.c_void_p
            kernel.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            kernel.SetThreadPriority(kernel.GetCurrentThread(), -1)
        elif hasattr(os, "setpriority"):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (AttributeError, OSError):
        logger.debug("Thread priority adjustment unavailable", exc_info=True)


def empty_counts() -> dict:
    return {
        "lenses": 0,
        "total_lenses": 0,
        "images": 0,
        "positions": {},
        "errors": {},
        "last_saved_at": None,
    }


def add_counts(counts: dict, request: RecordingRequest) -> None:
    counts["lenses"] += 1
    counts["total_lenses"] += 1
    counts["images"] += len(request.sample.images)
    position = str(request.sample.position)
    counts["positions"][position] = counts["positions"].get(position, 0) + 1
    for key in request.defect_keys:
        counts["errors"][key] = counts["errors"].get(key, 0) + 1


class RecordingQueue:
    def __init__(
        self,
        path: Path,
        on_saved: Callable[[str], None],
        on_error: Callable[[str], None],
        *,
        writer: Callable[[RecordingRequest, Path], None] = export_lens,
        capacity: int = MAX_PENDING_LENSES,
    ):
        self.path = path
        self.on_saved = on_saved
        self.on_error = on_error
        self.writer = writer
        self.capacity = capacity
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._closing = False
        # Keep WAL open between short per-operation connections. Otherwise
        # closing the last connection checkpoints/deletes WAL on every frame.
        path.parent.mkdir(parents=True, exist_ok=True)
        self._anchor = sqlite3.connect(path, check_same_thread=False)
        try:
            self._anchor.execute("PRAGMA journal_mode=WAL")
            with self._database() as db:
                initialize_queue_database(db, path)
        except BaseException:
            self._anchor.close()
            raise

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db
        finally:
            db.close()

    def start(self) -> None:
        with self._condition:
            if self._closing:
                raise RuntimeError("Image recording is shutting down")
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run_safely, name="bv4cam-image-writer", daemon=True
                )
                self._thread.start()
            elif not self._thread.is_alive():
                raise OSError(
                    "Image writer stopped unexpectedly; check System Messages and restart the backend"
                )

    def enqueue(self, request: RecordingRequest, baseline: dict) -> None:
        with self._condition:
            if self._closing:
                raise RuntimeError("Image recording is shutting down")
            with self._database() as db:
                self._require_capacity(db)
                db.execute(
                    "INSERT OR IGNORE INTO recording_runs(key,counts,sequence,baseline,capture_key) VALUES (?, ?, ?, ?, ?)",
                    (
                        request.run_key,
                        json.dumps(baseline),
                        baseline["total_lenses"],
                        json.dumps(baseline),
                        request.run_key.split(":", 1)[0],
                    ),
                )
                sequence = (
                    db.execute(
                        "SELECT sequence FROM recording_runs WHERE key=?",
                        (request.run_key,),
                    ).fetchone()[0]
                    + 1
                )
                db.execute(
                    "UPDATE recording_runs SET sequence=? WHERE key=?",
                    (sequence, request.run_key),
                )
                payload = request.model_copy(update={"sequence": sequence})
                db.execute(
                    "INSERT INTO recording_tasks(run_key,payload,position,defect_keys,images) VALUES (?,?,?,?,?)",
                    (
                        request.run_key,
                        payload.model_dump_json(),
                        str(request.sample.position),
                        json.dumps(request.defect_keys),
                        len(request.sample.images),
                    ),
                )
            self.start()
            self._condition.notify_all()

    def _require_capacity(self, db: sqlite3.Connection) -> None:
        count = db.execute("SELECT COUNT(*) FROM recording_tasks").fetchone()[0]
        if count >= self.capacity:
            raise OSError(
                f"Image storage queue full ({self.capacity} requests). "
                "Inspection stopped rather than dropping images. "
                "Check storage speed/free space and System Messages."
            )

    def enqueue_inspection_images(self, request: InspectionImages) -> None:
        target_key = str(request.target / request.export_id)
        with self._condition:
            if self._closing:
                raise RuntimeError("Image recording is shutting down")
            with self._database() as db:
                if db.execute(
                    "SELECT 1 FROM recording_tasks WHERE raw_target=?",
                    (target_key,),
                ).fetchone():
                    return
                self._require_capacity(db)
                db.execute(
                    "INSERT INTO recording_tasks(run_key,payload,position,defect_keys,images,raw_target) "
                    "VALUES (?, ?, '', '[]', ?, ?)",
                    (
                        INSPECTION_EXPORT_RUN_KEY,
                        request.model_dump_json(),
                        len(request.sources),
                        target_key,
                    ),
                )
            self.start()
            self._condition.notify_all()

    def counts(self, run_key: str, baseline: dict) -> tuple[dict, dict]:
        """Completed counters and reservations, including failed retained tasks."""
        with self._database() as db:
            db.execute("BEGIN")  # Counts and reservations must share a snapshot.
            row = db.execute(
                "SELECT counts FROM recording_runs WHERE key=?", (run_key,)
            ).fetchone()
            saved = json.loads(row[0]) if row else baseline
            runs = db.execute(
                "SELECT counts,baseline FROM recording_runs WHERE capture_key=? ORDER BY rowid",
                (run_key.split(":", 1)[0],),
            ).fetchall()
            if runs:
                initial = json.loads(runs[0][1])
                saved["total_lenses"] = initial["total_lenses"]
                saved["images"] = initial["images"]
                for completed, original in runs:
                    completed, original = json.loads(completed), json.loads(original)
                    saved["total_lenses"] += (
                        completed["total_lenses"] - original["total_lenses"]
                    )
                    saved["images"] += completed["images"] - original["images"]
            reserved = json.loads(json.dumps(saved))
            for position, keys, lenses, images in db.execute(
                "SELECT position,defect_keys,COUNT(*),SUM(images) FROM recording_tasks "
                "WHERE run_key=? GROUP BY position,defect_keys",
                (run_key,),
            ):
                reserved["lenses"] += lenses
                reserved["total_lenses"] += lenses
                reserved["images"] += images
                reserved["positions"][position] = (
                    reserved["positions"].get(position, 0) + lenses
                )
                for key in json.loads(keys):
                    reserved["errors"][key] = reserved["errors"].get(key, 0) + lenses
            return saved, reserved

    def pending(self) -> int:
        with self._database() as db:
            return db.execute("SELECT COUNT(*) FROM recording_tasks").fetchone()[0]

    def retry_failed(self) -> int:
        """Re-arm retained failed requests without changing payloads or counters.

        A successful export is counted and deleted in the same transaction;
        failed tasks still own their original quota reservation and destination.
        Concurrent retries cannot duplicate them because only 'failed' rows are
        transitioned. The normal single writer performs the actual retry.
        """
        with self._condition:
            # Check shutdown/dead-writer state before changing any journal rows.
            self.start()
            with self._database() as db:
                retried = db.execute(
                    "UPDATE recording_tasks SET status='pending',error=NULL "
                    "WHERE status='failed'"
                ).rowcount
            if retried:
                self._condition.notify_all()
            return retried

    def close(self) -> None:
        """Stop accepting, finish queued exports; failed requests stay on disk."""
        with self._condition:
            self._closing = True
            self._condition.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join()
        self._anchor.close()

    def _run(self) -> None:
        lower_writer_priority()
        while True:
            with self._condition:
                with self._database() as db:
                    row = db.execute(
                        "SELECT id,payload,raw_target,run_key FROM recording_tasks "
                        "WHERE status='pending' ORDER BY id LIMIT 1"
                    ).fetchone()
                if row is None:
                    if self._closing:
                        return
                    self._condition.wait()
                    continue
            identifier, payload, raw_target, run_key = row
            try:
                if raw_target is not None:
                    if run_key == INSPECTION_EXPORT_RUN_KEY:
                        images = InspectionImages.model_validate_json(payload)
                        staging = images.target / f".inspection-images-{identifier}"
                        export_inspection_images(images, staging)
                    else:
                        originals = OriginalImages.model_validate_json(payload)
                        save_image_set(originals.target, originals.sources)
                    with self._database() as db:
                        db.execute(
                            "DELETE FROM recording_tasks WHERE id=?", (identifier,)
                        )
                    if run_key == INSPECTION_EXPORT_RUN_KEY:
                        with suppress(OSError):
                            forget_export_names(staging)
                    continue
                request = RecordingRequest.model_validate_json(payload)
                staging = Path(request.root) / f".recording-{identifier}"
                self.writer(request, staging)
                # Count + deletion share a transaction. Replaying an interrupted
                # export overwrites the same filenames and counts it only once.
                with self._database() as db:
                    counts = json.loads(
                        db.execute(
                            "SELECT counts FROM recording_runs WHERE key=?",
                            (request.run_key,),
                        ).fetchone()[0]
                    )
                    add_counts(counts, request)
                    counts["last_saved_at"] = datetime.now(timezone.utc).isoformat()
                    db.execute(
                        "UPDATE recording_runs SET counts=? WHERE key=?",
                        (json.dumps(counts), request.run_key),
                    )
                    db.execute("DELETE FROM recording_tasks WHERE id=?", (identifier,))
            except Exception as error:
                with self._database() as db:
                    db.execute(
                        "UPDATE recording_tasks SET status='failed',error=? WHERE id=?",
                        (str(error), identifier),
                    )
                self._report(
                    f"Image storage request {identifier} failed: {error}. "
                    "Request retained; correct the storage/source problem and restart "
                    "the backend to retry. Inspection can continue."
                )
                continue
            with suppress(OSError):
                forget_export_names(staging)
            try:
                self.on_saved(request.run_key)
            except Exception as error:
                # Exports/counts already committed. Startup reconciles the JSON
                # mirror; don't retry/recount a successfully stored lens.
                self._report(f"Image storage counters could not be refreshed: {error}")

    def _run_safely(self) -> None:
        try:
            self._run()
        except Exception as error:
            self._report(
                f"Image storage worker stopped: {error}. Queued requests remain on disk; restart after correcting the storage problem."
            )

    def _report(self, message: str) -> None:
        try:
            self.on_error(message)
        except Exception:
            logger.exception(message)
