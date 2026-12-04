"""Incremental, rebuildable SQLite search index over canonical result JSONL.

The append/commit path stays untouched. Only this read side indexes results,
using bounded line reads and a single transaction per refresh. No image paths
are copied into this index. Its hidden database lives inside results/, so the
existing guarded history clear also removes it. Partial last rows are retried
on the next append, and corrupt data is reported rather than becoming OK.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path
from typing import BinaryIO

from pydantic import ValidationError

from app.core.identifiers import validate_dataset_id
from app.models.inspection import SampleInspection
from app.models.inspection_history import (
    HistoryFilters,
    HistoryItem,
    HistoryPage,
    HistorySummary,
)
from app.persistence.database import connect_database, enable_concurrent_reads

MAX_ROW_BYTES = 8 * 1024 * 1024
MAX_SOURCE_FILES = 10000
MAX_EXPORT_ROWS = 50000
MAX_EXPORT_BYTES = 16 * 1024 * 1024
MAX_DEFECT_CLASSES = 1000
_LOCK = threading.RLock()
_ORDER = " ORDER BY r.created_ts DESC, r.dataset_id ASC, r.byte_offset DESC"


class HistoryLimitError(ValueError):
    """An explicit query/export bound was exceeded; ask for narrower filters."""


@dataclass(frozen=True)
class DatasetHistoryCount:
    inspected: int
    last_inspected_ts: float | None
    invalid_rows: int
    pending_rows: int
    unreadable_files: int


def _linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _index_path(root: Path) -> Path:
    directory = root / "results"
    target = directory / ".inspection-history.sqlite3"
    if _linked(directory) or _linked(target):
        raise OSError("History index cannot follow a linked managed storage location")
    return target


def _prepare(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in {0, 1}:
        raise sqlite3.DatabaseError("Unsupported history index schema")
    enable_concurrent_reads(connection)
    if version == 1:
        return
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS source_files (
            dataset_id TEXT PRIMARY KEY, device TEXT NOT NULL DEFAULT '0',
            inode TEXT NOT NULL DEFAULT '0', size INTEGER NOT NULL DEFAULT 0,
            mtime_ns INTEGER NOT NULL DEFAULT 0, indexed_offset INTEGER NOT NULL DEFAULT 0,
            prefix_length INTEGER NOT NULL DEFAULT 0, prefix_sha TEXT NOT NULL DEFAULT '',
            edge_length INTEGER NOT NULL DEFAULT 0, edge_sha TEXT NOT NULL DEFAULT '',
            invalid_rows INTEGER NOT NULL DEFAULT 0, pending_rows INTEGER NOT NULL DEFAULT 0,
            unreadable INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS history_rows (
            dataset_id TEXT NOT NULL REFERENCES source_files(dataset_id) ON DELETE CASCADE,
            byte_offset INTEGER NOT NULL, sample_id TEXT NOT NULL,
            created_at TEXT NOT NULL, created_ts REAL NOT NULL,
            wt_index INTEGER NOT NULL, position INTEGER NOT NULL, status TEXT NOT NULL,
            defect_names TEXT NOT NULL, engines TEXT NOT NULL, elapsed_ms REAL,
            defect_search TEXT NOT NULL, engine_search TEXT NOT NULL,
            PRIMARY KEY(dataset_id, byte_offset)
        );
        CREATE TABLE IF NOT EXISTS history_defects (
            dataset_id TEXT NOT NULL, byte_offset INTEGER NOT NULL,
            name TEXT NOT NULL, occurrences INTEGER NOT NULL,
            PRIMARY KEY(dataset_id, byte_offset, name),
            FOREIGN KEY(dataset_id, byte_offset)
                REFERENCES history_rows(dataset_id, byte_offset) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_history_time ON history_rows(created_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_history_status_time ON history_rows(status, created_ts DESC);
        CREATE INDEX IF NOT EXISTS idx_history_tray ON history_rows(dataset_id, wt_index);
        PRAGMA user_version=1;
    """)


def _digest(stream: BinaryIO, start: int, length: int) -> str:
    stream.seek(start)
    return hashlib.sha256(stream.read(length)).hexdigest()


def _bounded_line(stream: BinaryIO, end: int) -> tuple[bytes | None, bool]:
    remaining = end - stream.tell()
    content = stream.readline(min(remaining, MAX_ROW_BYTES + 1))
    oversized = len(content) > MAX_ROW_BYTES
    if oversized:
        last = content[-1:]
        while last != b"\n" and stream.tell() < end:
            block = stream.readline(min(end - stream.tell(), 65536))
            last = block[-1:]
        return None, last == b"\n"
    return content, content.endswith(b"\n")


def _normalized_row(
    content: bytes, dataset_id: str
) -> tuple[HistoryItem, Counter[str]]:
    record = SampleInspection.model_validate_json(content)
    if record.dataset_id != dataset_id or record.position < 1 or record.wt_index < 1:
        raise ValueError("Result identity does not match its result file")
    validate_dataset_id(record.sample_id)
    if not record.channels:
        raise ValueError("An inspection without channel results is incomplete")
    statuses = {channel.status for channel in record.channels}
    derived = "NOK" if "NOK" in statuses else "WARN" if "WARN" in statuses else "OK"
    if record.status != derived:
        raise ValueError("Result status is inconsistent with its channels")
    elapsed = [channel.elapsed_ms for channel in record.channels]
    if any(not math.isfinite(value) or value < 0 for value in elapsed):
        raise ValueError("Invalid elapsed time")
    if any(
        not defect.name.strip() or not math.isfinite(defect.confidence)
        for defect in record.defects
    ):
        raise ValueError("Invalid defect information")
    occurrences = Counter(item.name for item in record.defects)
    engines = {channel.engine for channel in record.channels if channel.engine}
    for channel in record.channels:
        executed = channel.measurements.get("pipeline_executed")
        if isinstance(executed, str):
            engines.update(
                stage.strip() for stage in executed.split(",") if stage.strip()
            )
    created = record.created_at
    # Old locally recorded naive timestamps are retained as UTC; new filter
    # timestamps must always be explicit about their timezone.
    created = (
        created.replace(tzinfo=timezone.utc)
        if created.utcoffset() is None
        else created.astimezone(timezone.utc)
    )
    return HistoryItem(
        dataset_id=dataset_id,
        sample_id=record.sample_id,
        created_at=created,
        wt_index=record.wt_index,
        position=record.position,
        status=record.status,
        defect_names=sorted(occurrences, key=str.casefold),
        engines=sorted(engines, key=str.casefold),
        elapsed_ms=max(elapsed),
    ), occurrences


def _index_source(connection: sqlite3.Connection, path: Path, dataset_id: str) -> None:
    if _linked(path):
        raise OSError("History index cannot follow linked result files")
    metadata = path.stat()
    previous = connection.execute(
        "SELECT * FROM source_files WHERE dataset_id=?", (dataset_id,)
    ).fetchone()
    if (
        previous
        and not previous["unreadable"]
        and all(
            previous[key] == value
            for key, value in (
                ("device", str(metadata.st_dev)),
                ("inode", str(metadata.st_ino)),
                ("size", metadata.st_size),
                ("mtime_ns", metadata.st_mtime_ns),
            )
        )
    ):
        return
    with path.open("rb") as source:
        append = bool(
            previous
            and not previous["unreadable"]
            and previous["device"] == str(metadata.st_dev)
            and previous["inode"] == str(metadata.st_ino)
            and metadata.st_size > previous["size"]
            and _digest(source, 0, previous["prefix_length"]) == previous["prefix_sha"]
            and _digest(
                source,
                max(0, previous["size"] - previous["edge_length"]),
                previous["edge_length"],
            )
            == previous["edge_sha"]
        )
        if not append:
            connection.execute(
                "DELETE FROM source_files WHERE dataset_id=?", (dataset_id,)
            )
            connection.execute(
                "INSERT INTO source_files(dataset_id) VALUES(?)", (dataset_id,)
            )
        offset = previous["indexed_offset"] if append else 0
        invalid = previous["invalid_rows"] if append else 0
        pending = 0
        source.seek(offset)
        while source.tell() < metadata.st_size:
            start = source.tell()
            content, complete = _bounded_line(source, metadata.st_size)
            if not complete:
                pending = 1
                break
            offset = source.tell()
            if content is not None and not content.strip():
                continue
            try:
                if content is None:
                    raise ValueError("Result exceeds the supported row size")
                item, occurrences = _normalized_row(content, dataset_id)
                connection.execute(
                    "INSERT INTO history_rows VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        dataset_id,
                        start,
                        item.sample_id,
                        item.created_at.isoformat(),
                        item.created_at.timestamp(),
                        item.wt_index,
                        item.position,
                        item.status,
                        json.dumps(item.defect_names, ensure_ascii=False),
                        json.dumps(item.engines, ensure_ascii=False),
                        item.elapsed_ms,
                        "\n".join(item.defect_names).casefold(),
                        "\n".join(item.engines).casefold(),
                    ),
                )
                connection.executemany(
                    "INSERT INTO history_defects VALUES(?,?,?,?)",
                    (
                        (dataset_id, start, name, count)
                        for name, count in occurrences.items()
                    ),
                )
            except (ValueError, ValidationError, OverflowError):
                invalid += 1
        prefix_length = min(metadata.st_size, 4096)
        edge_length = min(metadata.st_size, 128)
        prefix_sha = _digest(source, 0, prefix_length)
        edge_sha = _digest(source, metadata.st_size - edge_length, edge_length)
        connection.execute(
            "UPDATE source_files SET device=?,inode=?,size=?,mtime_ns=?,indexed_offset=?,prefix_length=?,prefix_sha=?,edge_length=?,edge_sha=?,invalid_rows=?,pending_rows=?,unreadable=0 WHERE dataset_id=?",
            (
                str(metadata.st_dev),
                str(metadata.st_ino),
                metadata.st_size,
                metadata.st_mtime_ns,
                offset,
                prefix_length,
                prefix_sha,
                edge_length,
                edge_sha,
                invalid,
                pending,
                dataset_id,
            ),
        )


def _refresh(connection: sqlite3.Connection, directory: Path) -> None:
    seen: set[str] = set()
    for path in directory.glob("*.jsonl"):
        try:
            dataset_id = validate_dataset_id(path.stem)
        except ValueError:
            continue
        seen.add(dataset_id)
        if len(seen) > MAX_SOURCE_FILES:
            raise HistoryLimitError(
                "History contains too many source files; archive older datasets"
            )
        try:
            _index_source(connection, path, dataset_id)
        except FileNotFoundError:
            seen.discard(dataset_id)
        except OSError:
            connection.execute(
                "DELETE FROM source_files WHERE dataset_id=?", (dataset_id,)
            )
            connection.execute(
                "INSERT INTO source_files(dataset_id,unreadable) VALUES(?,1)",
                (dataset_id,),
            )
    existing = connection.execute("SELECT dataset_id FROM source_files").fetchall()
    connection.executemany(
        "DELETE FROM source_files WHERE dataset_id=?",
        ((row["dataset_id"],) for row in existing if row["dataset_id"] not in seen),
    )


def _where(filters: HistoryFilters) -> tuple[str, list[str | int | float]]:
    clauses: list[str] = []
    parameters: list[str | int | float] = []
    for field in ("dataset_id", "status", "wt_index"):
        value = getattr(filters, field)
        if value is not None:
            clauses.append(f"r.{field}=?")
            parameters.append(value)
    for field in ("defect", "engine"):
        value = getattr(filters, field)
        if value:
            clauses.append(f"instr(r.{field}_search,?)>0")
            parameters.append(value.casefold())
    if filters.since:
        clauses.append("r.created_ts>=?")
        parameters.append(filters.since.timestamp())
    if filters.until:
        clauses.append("r.created_ts<=?")
        parameters.append(filters.until.timestamp())
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), parameters


def _summary(connection: sqlite3.Connection, filters: HistoryFilters) -> HistorySummary:
    where, parameters = _where(filters)
    counts = dict(
        connection.execute(
            "SELECT r.status,count(*) FROM history_rows r"
            + where
            + " GROUP BY r.status",
            parameters,
        ).fetchall()
    )
    defects = connection.execute(
        "SELECT d.name,sum(d.occurrences) FROM history_defects d JOIN history_rows r ON r.dataset_id=d.dataset_id AND r.byte_offset=d.byte_offset"
        + where
        + " GROUP BY d.name ORDER BY d.name LIMIT ?",
        [*parameters, MAX_DEFECT_CLASSES + 1],
    ).fetchall()
    if len(defects) > MAX_DEFECT_CLASSES:
        raise HistoryLimitError(
            "Too many defect classes in this report; narrow the search"
        )
    source_where = " WHERE dataset_id=?" if filters.dataset_id else ""
    source_parameters = [filters.dataset_id] if filters.dataset_id else []
    invalid = connection.execute(
        "SELECT coalesce(sum(invalid_rows),0),coalesce(sum(pending_rows),0),coalesce(sum(unreadable),0) FROM source_files"
        + source_where,
        source_parameters,
    ).fetchone()
    return HistorySummary(
        inspected=sum(counts.values()),
        ok=counts.get("OK", 0),
        nok=counts.get("NOK", 0),
        warn=counts.get("WARN", 0),
        defect_counts=dict(defects),
        invalid_rows=invalid[0],
        pending_rows=invalid[1],
        unreadable_files=invalid[2],
    )


def _item(row: sqlite3.Row) -> HistoryItem:
    return HistoryItem(
        dataset_id=row["dataset_id"],
        sample_id=row["sample_id"],
        created_at=row["created_at"],
        wt_index=row["wt_index"],
        position=row["position"],
        status=row["status"],
        defect_names=json.loads(row["defect_names"]),
        engines=json.loads(row["engines"]),
        elapsed_ms=row["elapsed_ms"],
    )


def search_history(
    root: Path, filters: HistoryFilters, limit: int = 50, offset: int = 0
) -> HistoryPage:
    if not 1 <= limit <= 200 or not 0 <= offset <= 1000000:
        raise ValueError("History pagination is out of range")
    directory = root / "results"
    with (
        _LOCK,
        connect_database(_index_path(root)) as connection,
    ):
        _prepare(connection)
        _refresh(connection, directory)
        summary = _summary(connection, filters)
        where, parameters = _where(filters)
        rows = connection.execute(
            "SELECT r.* FROM history_rows r" + where + _ORDER + " LIMIT ? OFFSET ?",
            [*parameters, limit, offset],
        ).fetchall()
        return HistoryPage(
            items=[_item(row) for row in rows],
            total=summary.inspected,
            limit=limit,
            offset=offset,
            summary=summary,
        )


def dataset_history_counts(root: Path) -> dict[str, DatasetHistoryCount]:
    """Reuse the read-side index for retention previews, without loading rows."""
    directory = root / "results"
    with (
        _LOCK,
        connect_database(_index_path(root)) as connection,
    ):
        _prepare(connection)
        _refresh(connection, directory)
        rows = connection.execute(
            "SELECT s.dataset_id,count(r.byte_offset),max(r.created_ts),s.invalid_rows,s.pending_rows,s.unreadable "
            "FROM source_files s LEFT JOIN history_rows r ON r.dataset_id=s.dataset_id GROUP BY s.dataset_id"
        ).fetchall()
        return {
            row[0]: DatasetHistoryCount(
                inspected=row[1],
                last_inspected_ts=row[2],
                invalid_rows=row[3],
                pending_rows=row[4],
                unreadable_files=row[5],
            )
            for row in rows
        }


def _safe_cell(value: str) -> str:
    # Excel interprets leading whitespace before formula markers too.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_history(root: Path, filters: HistoryFilters) -> bytes:
    directory = root / "results"
    with (
        _LOCK,
        connect_database(_index_path(root)) as connection,
    ):
        _prepare(connection)
        _refresh(connection, directory)
        summary = _summary(connection, filters)
        if summary.invalid_rows or summary.pending_rows or summary.unreadable_files:
            raise HistoryLimitError(
                "History contains unreadable or incomplete results. Resolve the history warning before exporting a complete report."
            )
        if summary.inspected > MAX_EXPORT_ROWS:
            raise HistoryLimitError(
                f"CSV export supports at most {MAX_EXPORT_ROWS:,} results. Narrow the search before exporting."
            )
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(
            [
                "Dataset",
                "Lens ID",
                "Inspected at (UTC)",
                "WT",
                "Position",
                "Result",
                "Defects",
                "Engines",
                "Inference time (ms)",
            ]
        )
        size = 3 + len(output.getvalue().encode("utf-8"))
        where, parameters = _where(filters)
        for row in connection.execute(
            "SELECT r.* FROM history_rows r" + where + _ORDER, parameters
        ):
            item = _item(row)
            buffer = io.StringIO(newline="")
            csv.writer(buffer).writerow(
                [
                    _safe_cell(item.dataset_id),
                    _safe_cell(item.sample_id),
                    item.created_at.isoformat(),
                    item.wt_index,
                    item.position,
                    item.status,
                    _safe_cell(", ".join(item.defect_names)),
                    _safe_cell(", ".join(item.engines)),
                    item.elapsed_ms if item.elapsed_ms is not None else "",
                ]
            )
            content = buffer.getvalue()
            size += len(content.encode("utf-8"))
            if size > MAX_EXPORT_BYTES:
                raise HistoryLimitError(
                    "CSV export exceeds 16 MiB. Narrow the search before exporting."
                )
            output.write(content)
        return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")
