"""Immutable recording requests and pixel export, independent of live UI state."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import BaseModel

from app.core.storage_budget import ensure_storage_space
from app.models.datasets import SampleRecord
from app.models.inspection import DefectPrediction, SampleInspection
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


class OriginalImages(BaseModel):
    target: Path
    sources: dict[str, Path]


class InspectionImages(OriginalImages):
    export_id: str
    status: Literal["OK", "WARN", "NOK"]
    defects: list[DefectPrediction]
    filename_prefix: str = ""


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
    names: set[str] = set()
    for channel, source in request.sources.items():
        stem = request.filename_prefix + source.stem
        if len(stem) > 96:
            base, parsed_channel, _ = parse_inspection_filename(source.name)
            stem = image_basename(request.filename_prefix + base)
            if parsed_channel == channel:
                stem += f".{channel}"
        else:
            stem = image_basename(stem)
        name = f"{stem}{source.suffix}"
        number = 2
        while name.casefold() in names:
            name = f"{stem}_{number}{source.suffix}"
            number += 1
        names.add(name.casefold())
        staged = staging / name
        ensure_storage_space(staging, source.stat().st_size)
        overlays = defects_for_illumination(localized, channel)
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
    for channel, record in request.sample.images.items():
        source = Path(record.absolute_path)
        name = f"{request.sequence:06d}_{basename}.{channel}"
        if request.folders:
            stamp = request.result.created_at.strftime("%H%M%S_%f")
            name = (
                f"{request.sequence:06d}_{stamp}_{image_basename(basename)}.{channel}"
            )
        with Image.open(source) as image:
            image.verify()
        raw = raw_staging / (name + source.suffix)
        shutil.copy2(source, raw)
        transfers.append((raw, Path("raw") / raw.name))
        annotated = defect_staging / (name + ".png")
        channel_overlays = defects_for_illumination(overlays, channel)
        _save_annotated(source, annotated, channel_overlays)
        transfers.append((annotated, Path("defects") / annotated.name))
        channel_result = next(
            (r for r in request.result.channels if r.channel == channel), None
        )
        defects = (
            channel_result.defects
            if channel_result
            else [d for d in request.result.defects if d.channel == channel]
        )
        sidecar = defect_staging / (name + ".json")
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
        transfers.append((sidecar, Path("defects") / sidecar.name))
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
