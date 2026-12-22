"""Immutable recording requests and pixel export, independent of live UI state."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from PIL import Image
from pydantic import BaseModel

from app.models.datasets import SampleRecord
from app.models.inspection import SampleInspection
from app.recording.images import _save_annotated, defects_for_illumination


class RecordingRequest(BaseModel):
    run_key: str
    root: str
    dataset: str
    sample: SampleRecord
    result: SampleInspection
    metadata: dict[str, str]
    defect_keys: list[str]
    sequence: int = 0


class OriginalImages(BaseModel):
    target: Path
    sources: dict[str, Path]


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
    overlays = {
        defect.model_dump_json(): defect
        for defect in [
            *request.result.defects,
            *(d for channel in request.result.channels for d in channel.defects),
        ]
    }
    basename = Path(request.sample.base_name.replace("\\", "/")).name
    transfers: list[tuple[Path, Path]] = []
    for channel, record in request.sample.images.items():
        source = Path(record.absolute_path)
        name = f"{request.sequence:06d}_{basename}.{channel}"
        with Image.open(source) as image:
            image.verify()
        raw = raw_staging / (name + source.suffix)
        shutil.copy2(source, raw)
        transfers.append((raw, root / "raw" / raw.name))
        annotated = defect_staging / (name + ".png")
        channel_overlays = defects_for_illumination(list(overlays.values()), channel)
        _save_annotated(source, annotated, channel_overlays)
        transfers.append((annotated, root / "defects" / annotated.name))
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
                    if any(d.source_engine == "ml" for d in overlays.values())
                    else "all-illuminations",
                    "inspection": request.result.model_dump(mode="json"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        transfers.append((sidecar, root / "defects" / sidecar.name))
    # Stage on the destination filesystem: publishing does not copy images
    # across disks a second time and never exposes a partially encoded file.
    for source, destination in transfers:
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)
    raw_staging.rmdir()
    defect_staging.rmdir()
    staging.rmdir()
