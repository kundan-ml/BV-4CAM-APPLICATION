"""Bounded private metadata backups; never restore or extract uploaded packages.

SQLite's online backup API captures committed WAL pages. Session rows are removed
from the copied account database (never from the live database). Allowlisted JSON
and result metadata are copied incrementally, then rechecked for concurrent
changes before publishing. Images/weights/runtime/licences are never traversed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import zipfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import uuid4

from app.core.config import settings
from app.core.runtime_paths import config_file, data_directory
from app.core.storage_budget import ensure_storage_space
from app.engines.ml_config import DETECTION_INI, parse_ml_configuration
from app.models.maintenance import (
    MetadataBackupFile,
    MetadataBackupManifest,
    MetadataBackupPreview,
)
from app.services import system_state as state
from app.services import user_store

MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_ENTRIES = 2048
_CHUNK = 64 * 1024
_DATA_JSON = frozenset(
    {
        "system_settings.json",
        "camera_settings.json",
        "camera_system.json",
        "image_filters.json",
        "focus_config.json",
        "hardware.json",
        "inspection_recipes.json",
        "statistics_runtime.json",
    }
)
_CONFIG_FILES = frozenset(
    {
        "ml-inspection.json",
        DETECTION_INI,
        "classification-inspection.json",
        "ml-inspection-tiled.ini",
        "status-symbol-legend.json",
        "tray-layout.json",
    }
)
_HISTORY = re.compile(
    r"data/(catalogs/[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.json|results/(?:runs/)?[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.jsonl)"
)
_REGISTRATION = re.compile(
    r"data/registration/(current|head-(?:[1-9]|[1-5][0-9]|6[0-4]))\.json"
)
_TRANSFER = re.compile(
    r"data/(Inbox|Outbox)/Machine/(Settings\.json|Registration\.json|Head(?:[1-9]|[1-5][0-9]|6[0-4])/Registration\.json)"
)
EXCLUSIONS = [
    "Raw images, previews, annotated images, snapshots and recordings",
    "HALCON licences, runtime, native libraries and algorithm files",
    "ML weights and external Python environments",
    "Environment files, runtime config.json and live sessions",
    "Recording queue payloads, logs, cache files and older backups",
]
WARNINGS = [
    "Private metadata backup: includes account password hashes, settings and history filenames. Store securely.",
    "Images are not included. Image paths may refer to another computer or unavailable source folders.",
    "Checksums and SQLite integrity are checked, but checksums do not establish authenticity. Use a trusted backup source.",
    "Automatic restoration is not implemented. Validation never writes to or replaces live application data.",
]
_README = (
    "BV 4CAM PRIVATE METADATA BACKUP — v1\n\n"
    "This is NOT a full image backup and is NOT a runnable application.\n"
    "Contains allowlisted machine/setup/model configuration, optional UI preferences, "
    "registration/Inbox/Outbox metadata, catalog JSON, canonical result JSONL, and coherent "
    "SQLite accounts/job-history snapshots where present. Account password hashes are private.\n"
    "Copied account sessions are removed and the copied database is vacuumed. Live sessions "
    "and live application data are never modified.\n\n"
    + "Excluded:\n- "
    + "\n- ".join(EXCLUSIONS)
    + "\n\nValidate this package in Maintenance before planning manual recovery. "
    "Checksum validation detects corruption, not an untrusted author. There is intentionally "
    "no automatic restore action: do not overwrite data in a running application. "
    "Keep original images separately, take a pre-recovery backup, use a compatible application "
    "version, preserve the intended data root, and verify accounts/history after any supervised recovery.\n"
)


class BackupError(ValueError):
    """Safe, user-facing failure; existing data must remain unchanged."""


@dataclass(frozen=True)
class _Source:
    path: Path
    archive_name: str
    database: bool = False
    accounts: bool = False
    fingerprint: tuple[int, int, int, int] | None = None


def _allowed_name(name: str) -> bool:
    if (
        not name
        or len(name) > 240
        or "\\" in name
        or name.startswith("/")
        or any(part in {"", ".", ".."} for part in name.split("/"))
        or str(PurePosixPath(name)) != name
    ):
        return False
    if name in {
        "README.txt",
        "data/application.sqlite3",
        "data/results/job_archive.sqlite3",
        "data/results/runs/runs.sqlite3",
        "ui-preferences.json",
    }:
        return True
    if name.startswith("data/") and name[5:] in _DATA_JSON:
        return True
    if name.startswith("config/") and name[7:] in _CONFIG_FILES:
        return True
    return bool(
        _HISTORY.fullmatch(name)
        or _REGISTRATION.fullmatch(name)
        or _TRANSFER.fullmatch(name)
    )


def _fingerprint(path: Path) -> tuple[int, int, int, int]:
    value = path.stat()
    return (value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _safe_source(
    path: Path, root: Path, name: str, *, database: bool = False, accounts: bool = False
) -> _Source | None:
    if path.is_symlink():
        raise BackupError(
            "A backup metadata source is a symbolic link. Use regular local files."
        )
    if not path.exists():
        return None
    cursor = path
    while cursor != root:
        if cursor.is_symlink():
            raise BackupError(
                "A backup metadata directory is a symbolic link. Use regular local folders."
            )
        if cursor.parent == cursor:
            raise BackupError(
                "Backup metadata source is outside its configured directory."
            )
        cursor = cursor.parent
    if root.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise BackupError("Backup metadata source is outside its configured directory.")
    if not stat.S_ISREG(path.stat().st_mode):
        raise BackupError("A backup metadata source is not a regular file.")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise BackupError(
            "A metadata file exceeds 64 MiB. Use a supervised offline backup for larger history."
        )
    return _Source(
        path, name, database, accounts, None if database else _fingerprint(path)
    )


def _inventory() -> dict[str, _Source]:
    root = settings._resolve_path(settings.storage_root)
    sources = {}

    def add(
        path: Path,
        base: Path,
        name: str,
        *,
        database: bool = False,
        accounts: bool = False,
    ):
        source = _safe_source(path, base, name, database=database, accounts=accounts)
        if source is not None:
            sources[name] = source
        if len(sources) > MAX_ENTRIES - 2:
            raise BackupError(
                "Metadata backup exceeds 2048 files. Use a supervised offline backup."
            )

    accounts = user_store.DB_PATH
    add(
        accounts,
        accounts.parent,
        "data/application.sqlite3",
        database=True,
        accounts=True,
    )
    if "data/application.sqlite3" not in sources:
        raise BackupError(
            "Account database is unavailable. Start the application normally before creating a backup."
        )
    for name in sorted(_DATA_JSON):
        add(root / name, root, f"data/{name}")
    for name in sorted(_CONFIG_FILES):
        path = config_file(name)
        add(path, path.parent, f"config/{name}")
    preferences = data_directory() / "ui-preferences.json"
    add(preferences, preferences.parent, "ui-preferences.json")
    for category, extension in (
        ("catalogs", ".json"),
        ("results", ".jsonl"),
        ("results/runs", ".jsonl"),
    ):
        folder = root / category
        if folder.is_symlink():
            raise BackupError("History metadata directory must not be a symbolic link.")
        if folder.exists():
            for path in folder.iterdir():
                if path.suffix.lower() != extension:
                    continue
                name = f"data/{category}/{path.name}"
                if not _allowed_name(name):
                    raise BackupError(
                        "History metadata contains an unsupported filename."
                    )
                add(path, root, name)
    add(
        root / "results" / "job_archive.sqlite3",
        root,
        "data/results/job_archive.sqlite3",
        database=True,
    )
    add(
        root / "results" / "runs" / "runs.sqlite3",
        root,
        "data/results/runs/runs.sqlite3",
        database=True,
    )
    add(root / "registration" / "current.json", root, "data/registration/current.json")
    for head in range(1, 65):
        add(
            root / "registration" / f"head-{head}.json",
            root,
            f"data/registration/head-{head}.json",
        )
    for folder in ("Inbox", "Outbox"):
        for relative in [
            "Settings.json",
            "Registration.json",
            *(f"Head{head}/Registration.json" for head in range(1, 65)),
        ]:
            add(
                root / folder / "Machine" / relative,
                root,
                f"data/{folder}/Machine/{relative}",
            )
    if sum(source.path.stat().st_size for source in sources.values()) > MAX_TOTAL_BYTES:
        raise BackupError(
            "Metadata exceeds 256 MiB. Use a supervised offline backup for larger history."
        )
    return sources


def _sqlite_copy(source: Path, destination: Path, *, accounts: bool) -> None:
    started = time.monotonic()
    with (
        closing(
            sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as original,
        closing(sqlite3.connect(destination)) as copy,
    ):
        page_size = original.execute("PRAGMA page_size").fetchone()[0]

        def progress(_status: int, _remaining: int, total: int):
            if total * page_size > MAX_FILE_BYTES:
                raise BackupError("SQLite metadata exceeds the 64 MiB per-file limit.")
            if time.monotonic() - started > 20:
                raise BackupError(
                    "Database backup timed out. Stop activity and try again."
                )

        original.backup(copy, pages=128, progress=progress, sleep=0.01)
        # A standalone backup must not depend on a WAL sidecar when reopened.
        copy.execute("PRAGMA journal_mode=DELETE")
        copy.execute("PRAGMA secure_delete=ON")
        if accounts:
            if (
                copy.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
                ).fetchone()
                is None
            ):
                raise BackupError("Account database schema is unavailable.")
            if copy.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_sessions'"
            ).fetchone():
                copy.execute("DELETE FROM auth_sessions")
        copy.commit()
        copy.execute("VACUUM")
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise BackupError("A copied metadata database failed its integrity check.")
    destination.chmod(0o600)


def _copy_file(source: Path, destination: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(source, flags)
    with os.fdopen(descriptor, "rb") as original, destination.open("xb") as copy:
        written = 0
        while chunk := original.read(_CHUNK):
            written += len(chunk)
            if written > MAX_FILE_BYTES:
                raise BackupError(
                    "Metadata source grew beyond its size limit. Stop activity and retry."
                )
            copy.write(chunk)
    destination.chmod(0o600)


def _checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(check_idle: Callable[[], None] | None = None) -> Path:
    sources = _inventory()
    base = (
        Path(state.SYSTEM_SETTINGS.output_directory).expanduser()
        if state.SYSTEM_SETTINGS.output_directory
        else settings._resolve_path(settings.storage_root)
    )
    if not base.is_absolute() or not base.is_dir():
        raise BackupError(
            "Configured output directory is missing. No fallback backup destination is used."
        )
    folder = base / "Backups"
    if folder.is_symlink():
        raise BackupError("Backup destination must not be a symbolic link.")
    ensure_storage_space(
        base,
        2 * sum(source.path.stat().st_size for source in sources.values())
        + 10 * 1024 * 1024,
    )
    folder.mkdir(mode=0o700, exist_ok=True)
    created_at = datetime.now(timezone.utc)
    filename = (
        f"BV4CAM-metadata-{created_at.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:12]}.zip"
    )
    target = folder / filename
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=folder) as directory:
        stage = Path(directory)
        entries = []
        total = 0
        for name, source in sorted(sources.items()):
            copied = stage / name
            copied.parent.mkdir(parents=True, exist_ok=True)
            if source.database:
                _sqlite_copy(source.path, copied, accounts=source.accounts)
            else:
                _copy_file(source.path, copied)
            size = copied.stat().st_size
            total += size
            if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                raise BackupError("Copied metadata exceeds the backup size limit.")
            entries.append(
                MetadataBackupFile(path=name, bytes=size, sha256=_checksum(copied))
            )
        readme = stage / "README.txt"
        readme.write_text(_README, encoding="utf-8")
        entries.append(
            MetadataBackupFile(
                path="README.txt", bytes=readme.stat().st_size, sha256=_checksum(readme)
            )
        )
        manifest = MetadataBackupManifest(created_at=created_at, files=entries)
        encoded = manifest.model_dump_json(indent=2).encode("utf-8")
        if len(encoded) > MAX_MANIFEST_BYTES:
            raise BackupError("Backup manifest exceeds the supported size.")
        archive_path = stage / "package.zip"
        with zipfile.ZipFile(
            archive_path, "x", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr("manifest.json", encoded)
            for entry in entries:
                archive.write(stage / entry.path, entry.path)
        if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise BackupError(
                "Compressed metadata exceeds 128 MiB. Use a supervised offline backup."
            )
        with archive_path.open("rb") as package:
            validate_backup(package)
        if _inventory() != sources:
            raise BackupError(
                "Configuration or history changed during backup. Stop activity and try again."
            )
        if check_idle is not None:
            check_idle()
        # Exclusive create never overwrites a previous backup, even on Windows.
        created = False
        try:
            with target.open("xb") as output, archive_path.open("rb") as source:
                created = True
                target.chmod(0o600)
                while chunk := source.read(_CHUNK):
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            if created:
                target.unlink(missing_ok=True)
            raise
    return target


def _check_database(data: bytes, *, accounts: bool) -> None:
    database = sqlite3.connect(":memory:")
    try:
        if not hasattr(database, "deserialize"):
            raise BackupError(
                "This Python SQLite build cannot validate database snapshots."
            )
        database.deserialize(data)
        database.execute("PRAGMA trusted_schema=OFF")
        database.execute("PRAGMA query_only=ON")
        started = time.monotonic()
        database.set_progress_handler(
            lambda: int(time.monotonic() - started > 5), 10000
        )
        if database.execute("PRAGMA integrity_check").fetchmany(2) != [("ok",)]:
            raise BackupError("Backup database failed its integrity check.")
        if accounts:
            tables = {
                row[0]
                for row in database.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "users" not in tables:
                raise BackupError("Backup account database does not contain users.")
            if (
                "auth_sessions" in tables
                and database.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0]
            ):
                raise BackupError(
                    "Backup must not contain live authentication sessions."
                )
    finally:
        database.close()


def validate_backup(source: BinaryIO) -> MetadataBackupPreview:
    source.seek(0, os.SEEK_END)
    if source.tell() > MAX_ARCHIVE_BYTES:
        raise BackupError("Backup ZIP exceeds the 128 MiB upload limit.")
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as archive:
            files = archive.infolist()
            if not 2 <= len(files) <= MAX_ENTRIES:
                raise BackupError("Backup entry count is outside the supported limit.")
            names = [entry.filename for entry in files]
            if len({name.casefold() for name in names}) != len(names):
                raise BackupError(
                    "Backup contains duplicate or case-conflicting paths."
                )
            if "manifest.json" not in names:
                raise BackupError("Backup manifest is missing.")
            total = 0
            for entry in files:
                mode = entry.external_attr >> 16
                if (
                    entry.is_dir()
                    or stat.S_ISLNK(mode)
                    or (stat.S_IFMT(mode) and not stat.S_ISREG(mode))
                    or entry.flag_bits & 1
                    or entry.compress_type
                    not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                    or (
                        entry.filename != "manifest.json"
                        and not _allowed_name(entry.filename)
                    )
                ):
                    raise BackupError(
                        "Backup contains an unsupported file or unsafe path."
                    )
                limit = (
                    MAX_MANIFEST_BYTES
                    if entry.filename == "manifest.json"
                    else MAX_FILE_BYTES
                )
                if (
                    entry.file_size > limit
                    or entry.file_size > max(entry.compress_size, 1) * 1000
                ):
                    raise BackupError(
                        "Backup contains an oversized or excessively compressed entry."
                    )
                total += entry.file_size
                if total > MAX_TOTAL_BYTES:
                    raise BackupError("Expanded backup exceeds 256 MiB.")
            manifest = MetadataBackupManifest.model_validate_json(
                archive.read("manifest.json")
            )
            declared = {entry.path: entry for entry in manifest.files}
            if len(declared) != len(manifest.files) or set(declared) != set(names) - {
                "manifest.json"
            }:
                raise BackupError("Backup inventory does not match its manifest.")
            if (
                "data/application.sqlite3" not in declared
                or "README.txt" not in declared
            ):
                raise BackupError(
                    "Backup account snapshot or instructions are missing."
                )
            for name, declaration in declared.items():
                info = archive.getinfo(name)
                if declaration.bytes != info.file_size:
                    raise BackupError("Backup file size does not match its manifest.")
                digest = hashlib.sha256()
                consumed = 0
                with archive.open(info) as entry:
                    while chunk := entry.read(_CHUNK):
                        consumed += len(chunk)
                        if consumed > MAX_FILE_BYTES:
                            raise BackupError(
                                "Backup entry exceeded its declared limit."
                            )
                        digest.update(chunk)
                if (
                    consumed != declaration.bytes
                    or digest.hexdigest() != declaration.sha256
                ):
                    raise BackupError(
                        "Backup checksum verification failed. Package is damaged or altered."
                    )
                if name.endswith(".sqlite3"):
                    _check_database(
                        archive.read(name), accounts=name == "data/application.sqlite3"
                    )
                elif name == f"config/{DETECTION_INI}":
                    try:
                        parse_ml_configuration(Path(name), archive.read(name))
                    except ValueError as error:
                        raise BackupError("Backup detection INI is invalid.") from error
                elif name.endswith(".json"):
                    if not isinstance(json.loads(archive.read(name)), dict):
                        raise BackupError(
                            "Backup JSON metadata must contain an object."
                        )
                elif name.endswith(".jsonl"):
                    with archive.open(name) as entry:
                        while line := entry.readline(MAX_FILE_BYTES + 1):
                            if len(line) > MAX_FILE_BYTES or (
                                line.strip() and not isinstance(json.loads(line), dict)
                            ):
                                raise BackupError("Backup result metadata is invalid.")
            return MetadataBackupPreview(
                created_at=manifest.created_at,
                file_count=len(declared),
                total_bytes=sum(entry.bytes for entry in manifest.files),
                contains_accounts=True,
                contains_history=any(
                    name.startswith(("data/results/", "data/catalogs/"))
                    for name in declared
                ),
                exclusions=list(EXCLUSIONS),
                warnings=list(WARNINGS),
            )
    except BackupError:
        raise
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        zipfile.BadZipFile,
        RuntimeError,
        NotImplementedError,
    ) as error:
        raise BackupError(
            "Backup is unreadable, corrupted or has an unsupported format."
        ) from error
