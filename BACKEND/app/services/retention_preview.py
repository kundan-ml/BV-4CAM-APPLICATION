"""Manual retention assessment only: never unlink, move or delete user data.

Dataset-level ownership of upload sources, optimized images and archived job
baselines is not authoritative enough for automatic deletion. This preview
therefore measures only safely identifiable catalog/result/cache files and
leaves every raw input, recording, snapshot and database untouched.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.identifiers import validate_dataset_id
from app.models.datasets import DatasetManifest
from app.models.retention import RetentionDataset, RetentionPreview
from app.persistence.inspection_runs import BatchRun
from app.services.inspection_history import dataset_history_counts

MAX_CATALOGS = 10000
MAX_CATALOG_BYTES = 64 * 1024 * 1024


def _linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _managed_size(path: Path) -> tuple[int, bool]:
    if _linked(path):
        return 0, True
    if not path.exists():
        return 0, False
    if path.is_file():
        return path.stat().st_size, False
    size, incomplete = 0, False

    def failed(_error: OSError):
        nonlocal incomplete
        incomplete = True

    for current, directories, filenames in os.walk(
        path, followlinks=False, onerror=failed
    ):
        base = Path(current)
        safe_directories = []
        for name in directories:
            if _linked(base / name):
                incomplete = True
            else:
                safe_directories.append(name)
        directories[:] = safe_directories
        for name in filenames:
            child = base / name
            try:
                metadata = child.lstat()
                if stat.S_ISREG(metadata.st_mode):
                    size += metadata.st_size
                else:
                    incomplete = True
            except OSError:
                incomplete = True
    return size, incomplete


def _batch_usage(directory: Path) -> dict[str, tuple[datetime, int, bool]]:
    database = directory / "runs.sqlite3"
    if _linked(directory) or _linked(database):
        raise ValueError("Retention preview does not follow linked run archives")
    if not database.is_file():
        return {}
    usage: dict[str, tuple[datetime, int, bool]] = {}
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        for job_id, dataset_id, payload in db.execute(
            "SELECT job_id,dataset_id,state_json FROM runs"
        ):
            job = BatchRun.model_validate_json(payload).job
            if job.id != job_id or job.dataset_id != dataset_id:
                raise ValueError("Run archive identity mismatch")
            last = job.finished_at or job.started_at
            if last.utcoffset() is None:
                last = last.replace(tzinfo=timezone.utc)
            size, partial = _managed_size(
                directory / f"{validate_dataset_id(job_id)}.jsonl"
            )
            if dataset_id in usage:
                latest, total, incomplete = usage[dataset_id]
                last, size, partial = (
                    max(last, latest),
                    size + total,
                    partial or incomplete,
                )
            usage[dataset_id] = last, size, partial
    return usage


def preview_retention(
    root: Path, older_than_days: int, *, now: datetime | None = None
) -> RetentionPreview:
    if not 1 <= older_than_days <= 3650:
        raise ValueError("Choose an age from 1 to 3650 days")
    now = now or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("Retention time must include a timezone")
    cutoff = now.astimezone(timezone.utc) - timedelta(days=older_than_days)
    warnings = [
        "Preview only. No files are deleted and automatic deletion is disabled.",
        "Raw uploaded images and external input folders are retained. Snapshots, recordings, users, settings and backups are not deleted.",
        "Managed bytes include catalogues, committed results and cached previews only; raw-image and recording storage is not included.",
    ]
    catalog_folder = root / "catalogs"
    if (
        _linked(catalog_folder)
        or _linked(root / "results")
        or _linked(root / "previews")
    ):
        raise ValueError(
            "Retention preview does not follow linked managed storage folders"
        )
    counts = dataset_history_counts(root)
    runs = _batch_usage(root / "results" / "runs")
    eligible: list[RetentionDataset] = []
    invalid_catalogs, partial_sizes, count = 0, False, 0
    for path in catalog_folder.glob("*.json"):
        count += 1
        if count > MAX_CATALOGS:
            raise ValueError("Too many catalogues for one retention preview")
        try:
            dataset_id = validate_dataset_id(path.stem)
            if _linked(path) or path.stat().st_size > MAX_CATALOG_BYTES:
                raise ValueError("Unsafe or oversized catalogue")
            manifest = DatasetManifest.model_validate_json(path.read_bytes())
            if manifest.id != dataset_id:
                raise ValueError("Catalogue identity mismatch")
            if manifest.source_type == "setup-upload" or (
                manifest.source_type == "upload"
                and manifest.name
                in {
                    f"{label} · Camera Head {head}"
                    for label in ("Registration", "Focus Check")
                    for head in range(1, 5)
                }
            ):
                continue
            created_at = manifest.created_at
            created_at = (
                created_at.replace(tzinfo=timezone.utc)
                if created_at.utcoffset() is None
                else created_at.astimezone(timezone.utc)
            )
            if created_at >= cutoff:
                continue
            result = counts.get(dataset_id)
            # Recent re-inspection keeps an old catalogue out of the candidates.
            last = (
                datetime.fromtimestamp(result.last_inspected_ts, timezone.utc)
                if result and result.last_inspected_ts is not None
                else None
            )
            run = runs.get(dataset_id)
            if run is not None and (last is None or run[0] > last):
                last = run[0]
            if last is not None and last >= cutoff:
                continue
            if result and (
                result.invalid_rows or result.pending_rows or result.unreadable_files
            ):
                invalid_catalogs += 1
                continue
            size = run[1] if run is not None else 0
            partial_sizes |= run is not None and run[2]
            for managed in (
                path,
                root / "results" / f"{dataset_id}.jsonl",
                root / "previews" / dataset_id,
            ):
                value, incomplete = _managed_size(managed)
                size += value
                partial_sizes |= incomplete
            eligible.append(
                RetentionDataset(
                    dataset_id=dataset_id,
                    created_at=created_at,
                    last_inspected_at=last,
                    sample_count=manifest.sample_count,
                    image_count=manifest.image_count,
                    result_count=result.inspected if result else 0,
                    managed_bytes=size,
                    external_inputs_retained=manifest.source_type == "local-path",
                )
            )
        except (ValueError, OSError):
            invalid_catalogs += 1
    if invalid_catalogs:
        warnings.append(
            f"{invalid_catalogs} catalogue(s) with unreadable, invalid or incomplete data were excluded; review diagnostics before cleanup."
        )
    if partial_sizes:
        warnings.append(
            "Some linked or unreadable cached files were excluded; displayed sizes are incomplete."
        )
    eligible.sort(key=lambda item: (item.created_at, item.dataset_id))
    return RetentionPreview(
        older_than_days=older_than_days,
        cutoff=cutoff,
        eligible=eligible,
        dataset_count=len(eligible),
        managed_bytes=sum(item.managed_bytes for item in eligible),
        warnings=warnings,
        invalid_catalogs=invalid_catalogs,
    )
