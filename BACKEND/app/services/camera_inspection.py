"""Commit one physical capture through existing ordered/live/recording boundaries."""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.core.identifiers import validate_dataset_id
from app.core.storage_budget import ensure_storage_space
from app.hardware.contracts import CapturedImage
from app.models.datasets import (
    DatasetManifest,
    FilenameMetadata,
    ImageRecord,
    SampleRecord,
)
from app.models.hardware import ImageFrame
from app.models.inspection import SampleInspection
from app.persistence.files import replace_bytes
from app.persistence.results import append_result, result_path
from app.services.catalog import load_manifest, save_manifest
from app.services.tray_layout import get_tray_layout


def saved_trays() -> dict[str, str]:
    try:
        saved = json.loads(
            (settings.storage_path / "camera_trays.json").read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict) or any(
        key not in {"1", "2", "3", "4"} or not isinstance(value, str)
        for key, value in saved.items()
    ):
        raise ValueError(
            "Camera tray cursor is invalid; existing data has been preserved"
        )
    for value in saved.values():
        validate_dataset_id(value)
    return saved


def prepare_capture(metadata, image, head, target: Path):
    return prepare_capture_set([(metadata, image, target)], head)


def prepare_capture_set(
    frames: list[tuple[ImageFrame, CapturedImage, Path]],
    head: int,
    *,
    automatic: bool = False,
) -> tuple[DatasetManifest, SampleRecord]:
    """Stage all actual illuminations as one lens, advancing position only once."""
    if not frames or len({metadata.channel for metadata, _, _ in frames}) != len(
        frames
    ):
        raise ValueError("Provide distinct actual camera illuminations")
    target = frames[0][2]
    capacity = int(get_tray_layout()["images_per_tray"])
    manifest = None
    previous = saved_trays().get(str(head))
    if previous:
        try:
            manifest = load_manifest(previous)
        except FileNotFoundError:
            pass
    if manifest is None or len(manifest.samples) >= capacity:
        dataset_id = uuid.uuid4().hex[:12]
        manifest = DatasetManifest(
            id=dataset_id,
            name=f"Camera inspection · Head {head}",
            source_type="upload",
            source_path=str(target.parent),
            created_at=datetime.now(timezone.utc),
            sample_count=0,
            image_count=0,
            categories={},
            channels={},
            samples=[],
        )
    root = target.parent
    root.mkdir(parents=True, exist_ok=True)
    ensure_storage_space(root, sum(len(image.png) for _, image, _ in frames))
    sample_id = uuid.uuid4().hex[:16]
    position = len(manifest.samples) + 1
    filename = target.name
    for _, image, path in frames:
        replace_bytes(path, image.png)
    sample = SampleRecord(
        id=sample_id,
        position=position,
        wt_index=1,
        category="Automatic camera inspection" if automatic else "Hardware test",
        base_name=filename.removesuffix(".png"),
        metadata=FilenameMetadata(
            machine=f"Camera {frames[0][0].serial}"
            if len(frames) == 1
            else f"Head {head}"
        ),
        images={
            metadata.channel: ImageRecord(
                channel=metadata.channel,
                filename=path.name,
                absolute_path=str(path),
                relative_path=path.name,
            )
            for metadata, _, path in frames
        },
    )
    return manifest, sample


def commit_capture(manifest, sample, result, head: int | None = None):
    manifest.samples.append(sample)
    manifest.sample_count = len(manifest.samples)
    manifest.image_count += len(sample.images)
    manifest.categories[sample.category] = (
        manifest.categories.get(sample.category, 0) + 1
    )
    for channel in sample.images:
        manifest.channels[channel] = manifest.channels.get(channel, 0) + 1
    save_manifest(manifest)
    append_result(result_path(manifest.id), result)
    if head is not None:
        # Finish the cursor write inside the accepted/drained commit step, too.
        remember_tray(head, manifest.id)


def inspection_result(manifest, sample, rows):
    if not rows:
        raise ValueError("No camera illumination was inspected")
    statuses = {row.status for row in rows}
    return SampleInspection(
        dataset_id=manifest.id,
        sample_id=sample.id,
        position=sample.position,
        wt_index=sample.wt_index,
        category=sample.category,
        status="NOK" if "NOK" in statuses else "WARN" if "WARN" in statuses else "OK",
        channels=rows,
        defects=[defect for row in rows for defect in row.defects],
        created_at=datetime.now(timezone.utc),
    )


def remember_tray(head, dataset_id):
    updated = {**saved_trays(), str(head): dataset_id}
    replace_bytes(
        settings.storage_path / "camera_trays.json", json.dumps(updated).encode("utf-8")
    )
