"""Blocking multipart import work, owned by the bounded upload executor.

Only the uniquely allocated, unpublished upload stage is removed on failure.
Never remove a local-path dataset or a successfully published catalog's source.
"""

from __future__ import annotations

import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from fastapi import HTTPException

from app.core.config import settings
from app.core.storage_budget import ensure_storage_space
from app.models.datasets import DatasetManifest
from app.services.catalog import scan_dataset

_COPY_BYTES = 1024 * 1024


def _destination(root: Path, relative: str) -> Path:
    portable = relative.replace("\\", "/")
    parts = portable.split("/")
    if (
        not portable
        or PureWindowsPath(portable).drive
        or any(part in {"", ".", ".."} for part in parts)
        or any(":" in part or "\0" in part for part in parts)
    ):
        raise HTTPException(400, f"Unsafe path {relative}")
    target = root.joinpath(*parts)
    if root.resolve() not in target.resolve().parents:
        raise HTTPException(400, f"Unsafe path {relative}")
    return target


def _copy_limited(source: BinaryIO, target: BinaryIO, remaining: int) -> int:
    copied = 0
    while block := source.read(min(_COPY_BYTES, remaining - copied + 1)):
        copied += len(block)
        if copied > remaining:
            raise HTTPException(413, "Upload too large")
        ensure_storage_space(Path(target.name).parent, len(block))
        target.write(block)
    return copied


def copy_frame_upload(source: BinaryIO, target: BinaryIO, remaining: int) -> int:
    return _copy_limited(source, target, remaining)


def import_folder(
    files: list[tuple[BinaryIO, str]],
    root: Path,
    normalize_root: Callable[[Path], Path],
    name: str,
    purpose: str,
) -> DatasetManifest:
    root.mkdir(parents=True, exist_ok=False)
    try:
        if len(files) > settings.max_upload_files:
            raise HTTPException(413, "Too many uploaded files")
        total = 0
        seen: set[str] = set()
        directories: set[str] = set()
        for source, relative in files:
            target = _destination(root, relative)
            key = str(target.relative_to(root)).casefold()
            if key in seen or key in directories:
                raise HTTPException(400, "Duplicate uploaded file path")
            parents = {
                str(parent).casefold()
                for parent in target.relative_to(root).parents
                if str(parent) != "."
            }
            if seen.intersection(parents):
                raise HTTPException(400, "An image path conflicts with a folder path")
            directories.update(parents)
            seen.add(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                total += _copy_limited(
                    source, output, settings.max_upload_mb * 1024 * 1024 - total
                )
        return scan_dataset(
            normalize_root(root),
            source_type="setup-upload" if purpose == "setup" else "upload",
            name=name,
        )
    except BaseException:
        shutil.rmtree(root)
        raise


def import_zip(
    source: BinaryIO,
    root: Path,
    normalize_root: Callable[[Path], Path],
    name: str,
) -> DatasetManifest:
    root.mkdir(parents=True, exist_ok=False)
    archive = root.with_suffix(".zip")
    try:
        maximum = settings.max_upload_mb * 1024 * 1024
        with archive.open("xb") as output:
            _copy_limited(source, output, maximum)
        with zipfile.ZipFile(archive) as zipped:
            members = zipped.infolist()
            if (
                sum(not member.is_dir() for member in members)
                > settings.max_upload_files
            ):
                raise HTTPException(413, "Too many archived files")
            if sum(member.file_size for member in members) > maximum:
                raise HTTPException(413, "Expanded ZIP exceeds upload limit")
            total = 0
            seen: set[str] = set()
            for member in members:
                target = _destination(root, member.filename.rstrip("/"))
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                key = str(target.relative_to(root)).casefold()
                if key in seen:
                    raise HTTPException(400, "Duplicate archived file path")
                seen.add(key)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(member) as image, target.open("xb") as output:
                    total += _copy_limited(image, output, maximum - total)
        return scan_dataset(normalize_root(root), source_type="zip-upload", name=name)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as error:
        shutil.rmtree(root)
        raise HTTPException(400, "Invalid or unsupported ZIP archive") from error
    except BaseException:
        shutil.rmtree(root)
        raise
    finally:
        archive.unlink(missing_ok=True)
