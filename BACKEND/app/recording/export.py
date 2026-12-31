"""Immutable recording requests and pixel export, independent of live UI state."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel

from app.core.storage_budget import ensure_storage_space
from app.models.datasets import SampleRecord
from app.models.inspection import DefectPrediction, SampleInspection
from app.persistence.files import replace_bytes
from app.recording.class_folders import (
    class_folders,
    image_basename,
    is_failing_defect,
    publish_class_images,
)
from app.recording.images import _save_annotated, defects_for_illumination
from app.utils.filename_parser import parse_inspection_filename


class RecordingRequest(BaseModel):
    run_key: str
    root: str
    dataset: str
    sample: SampleRecord
    result: SampleInspection
    metadata: dict[str, str]
    defect_keys: list[str]
    sequence: int = 0
    folders: tuple[str, ...] = ()
    original_filenames: bool = False


class OriginalImages(BaseModel):
    target: Path
    sources: dict[str, Path]


class InspectionImages(OriginalImages):
    export_id: str
    status: Literal["OK", "WARN", "NOK"]
    defects: list[DefectPrediction]
    filename_prefix: str = ""
    original_filenames: bool = False


def lens_findings(result: SampleInspection) -> list[DefectPrediction]:
    """Collect the whole lens's findings while preserving each finding's view."""
    return list(
        {
            defect.model_dump_json(): defect
            for defect in [
                *result.defects,
                *(defect for row in result.channels for defect in row.defects),
            ]
        }.values()
    )


def _name_plan(staging: Path) -> Path:
    return staging.parent / ".export-names" / (staging.name + ".plan")


def forget_export_names(staging: Path) -> None:
    plan = _name_plan(staging)
    plan.unlink(missing_ok=True)
    with suppress(OSError):
        plan.parent.rmdir()


def _numbered(path: Path, number: int) -> Path:
    return path if number == 1 else path.with_stem(f"{path.stem}_{number}")


def _reserve_names(
    root: Path,
    staging: Path,
    folders: tuple[str, ...],
    preferred: dict[str, list[Path]],
    *,
    reserve_existing: bool = True,
) -> dict[str, list[Path]]:
    """Reserve a collision suffix until the background queue acknowledges the export."""
    plan = _name_plan(staging)
    if reserve_existing and plan.is_file():
        numbers = json.loads(plan.read_bytes())["numbers"]
        return {
            channel: [_numbered(path, numbers[channel]) for path in paths]
            for channel, paths in preferred.items()
        }

    reserved = {
        path
        for other in (plan.parent.glob("*.plan") if reserve_existing else ())
        for path in json.loads(other.read_bytes())["paths"]
    }
    numbers: dict[str, int] = {}
    output: dict[str, list[Path]] = {}
    allocated: set[str] = set()
    for channel, paths in preferred.items():
        number = 1
        while True:
            targets = [_numbered(path, number) for path in paths]
            destinations = [
                Path(folder) / path for folder in folders for path in targets
            ]
            keys = {path.as_posix().casefold() for path in destinations}
            if not keys.intersection(reserved | allocated) and not (
                reserve_existing
                and any((root / path).exists() for path in destinations)
            ):
                break
            number += 1
        numbers[channel] = number
        output[channel] = targets
        allocated.update(keys)
    if reserve_existing:
        replace_bytes(
            plan, json.dumps({"numbers": numbers, "paths": sorted(allocated)}).encode()
        )
    return output


_LEGACY_LENS_PREFIX = re.compile(r"^(?:[0-9a-fA-F]{16}_)+(?=.)")


def _image_stem(
    source: Path, channel: str, prefix: str = "", *, original: bool = False
) -> str:
    if original:
        # Previously exported images can be loaded back as inspection sources.
        source = Path(_LEGACY_LENS_PREFIX.sub("", source.name))
        prefix = ""
    stem = prefix + source.stem
    if len(stem) > 96:
        base, parsed_channel, _ = parse_inspection_filename(source.name)
        if parsed_channel == channel:
            return image_basename(prefix + base) + f".{channel}"
    return image_basename(stem)


def export_inspection_images(request: InspectionImages, staging: Path) -> None:
    """Write class-organized inspection copies using stable filenames for retries."""
    staging.mkdir(parents=True, exist_ok=True)
    folders = class_folders(request.status, request.defects)
    localized = [
        defect
        for defect in request.defects
        if is_failing_defect(defect) and (defect.bbox_xywh_norm or defect.polygon_norm)
    ]
    transfers: list[tuple[Path, Path]] = []
    preferred = {
        channel: [
            Path(
                _image_stem(
                    source,
                    channel,
                    request.filename_prefix,
                    original=request.original_filenames,
                )
                + source.suffix
            )
        ]
        for channel, source in request.sources.items()
    }
    filenames = _reserve_names(
        request.target,
        staging,
        folders,
        preferred,
        reserve_existing=request.original_filenames,
    )
    for channel, source in request.sources.items():
        name = filenames[channel][0]
        staged = staging / name
        ensure_storage_space(staging, source.stat().st_size)
        overlays = defects_for_illumination(
            localized, channel, available_channels=request.sources
        )
        if overlays:
            _save_annotated(source, staged, overlays, bounding_boxes_only=True)
        else:
            shutil.copy2(source, staged)
        transfers.append((staged, Path(name)))
    publish_class_images(request.target, folders, transfers)
    staging.rmdir()


def export_uploaded_frame(request: InspectionImages) -> None:
    """Export a request-owned frame and remove staging files even on failure."""
    request.target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".frame-", dir=request.target) as stage:
        export_inspection_images(request, Path(stage) / "images")


def export_lens(request: RecordingRequest, staging: Path) -> None:
    """Publish raw bytes + overlays on all illuminations; safe to retry.

    A queue row remains durable until every artifact is published. A restart
    replays the same sequence/destinations, not a second set of images. Only
    this request's staging directory is ever cleaned or overwritten.
    """
    root = Path(request.root)
    staging.mkdir(parents=True, exist_ok=True)
    raw_staging, defect_staging = staging / "raw", staging / "defects"
    raw_staging.mkdir(exist_ok=True)
    defect_staging.mkdir(exist_ok=True)
    overlays = lens_findings(request.result)
    basename = Path(request.sample.base_name.replace("\\", "/")).name
    transfers: list[tuple[Path, Path]] = []
    preferred = {}
    for channel, record in request.sample.images.items():
        source = Path(record.absolute_path)
        if request.original_filenames:
            name = _image_stem(Path(record.filename), channel, original=True)
        elif request.folders:
            stamp = request.result.created_at.strftime("%H%M%S_%f")
            name = (
                f"{request.sequence:06d}_{stamp}_{image_basename(basename)}.{channel}"
            )
        else:
            name = f"{request.sequence:06d}_{basename}.{channel}"
        preferred[channel] = [
            Path("raw") / (name + source.suffix),
            Path("defects") / (name + ".png"),
            Path("defects") / (name + ".json"),
        ]
    filenames = (
        _reserve_names(root, staging, request.folders or ("",), preferred)
        if request.original_filenames
        else preferred
    )
    for channel, record in request.sample.images.items():
        source = Path(record.absolute_path)
        raw_path, annotated_path, sidecar_path = filenames[channel]
        with Image.open(source) as image:
            image.verify()
        raw = raw_staging / raw_path.name
        shutil.copy2(source, raw)
        transfers.append((raw, raw_path))
        annotated = defect_staging / annotated_path.name
        channel_overlays = defects_for_illumination(
            overlays, channel, available_channels=request.sample.images
        )
        _save_annotated(source, annotated, channel_overlays)
        transfers.append((annotated, annotated_path))
        channel_result = next(
            (r for r in request.result.channels if r.channel == channel), None
        )
        defects = (
            channel_result.defects
            if channel_result
            else [d for d in request.result.defects if d.channel == channel]
        )
        sidecar = defect_staging / sidecar_path.name
        sidecar.write_text(
            json.dumps(
                {
                    **request.metadata,
                    "dataset": request.dataset,
                    "sample_id": request.sample.id,
                    "position": request.sample.position,
                    "result": request.result.status,
                    "channel": channel,
                    "inspected_at": request.result.created_at.isoformat(),
                    "defects": [d.model_dump(mode="json") for d in defects],
                    "overlay_defects": [
                        d.model_dump(mode="json") for d in channel_overlays
                    ],
                    "overlay_scope": "channel-aware"
                    if any(d.source_engine == "ml" for d in overlays)
                    else "all-illuminations",
                    "inspection": request.result.model_dump(mode="json"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        transfers.append((sidecar, sidecar_path))
    # Stage on the destination filesystem: publishing does not copy images
    # across disks a second time and never exposes a partially encoded file.
    if request.folders:
        publish_class_images(root, request.folders, transfers)
    else:
        for source, relative in transfers:
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.replace(destination)
    raw_staging.rmdir()
    defect_staging.rmdir()
    staging.rmdir()
