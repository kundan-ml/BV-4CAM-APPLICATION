from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.core.identifiers import validate_dataset_id
from app.models.datasets import DatasetManifest, ImageRecord, SampleRecord
from app.persistence.files import replace_bytes
from app.persistence.manifest_cache import manifest_cache
from app.utils.filename_parser import parse_inspection_filename


def _dataset_id(source: str) -> str:
    raw = f"{source}|{datetime.now(timezone.utc).isoformat()}".encode()
    return hashlib.sha1(raw).hexdigest()[:12]


def _sample_id(folder: str, base_name: str) -> str:
    return hashlib.sha1(f"{folder}/{base_name}".encode()).hexdigest()[:16]


class DatasetInputError(ValueError):
    """A source folder cannot be mapped unambiguously to lenses."""


_SUPPORTED_IMAGE_SUFFIXES = {".bmp", ".tif", ".tiff"}
SETUP_IMAGE_SUFFIXES = _SUPPORTED_IMAGE_SUFFIXES | {".png"}
_POSITION_PATTERN = re.compile(
    r"(?:^|_)Position(?P<position>\d{1,2})(?:_|$)", re.IGNORECASE
)


def _position_from_name(filename: str, capacity: int) -> int | None:
    match = _POSITION_PATTERN.search(filename)
    if not match:
        return None
    position = int(match.group("position"))
    return position if 1 <= position <= capacity else None


def scan_dataset(
    root: Path, *, source_type: str, name: str | None = None, persist: bool = True
) -> DatasetManifest:
    from app.services.tray_layout import get_tray_layout

    capacity = int(get_tray_layout()["images_per_tray"])
    root = root.expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Dataset folder does not exist: {root}")
    suffixes = (
        SETUP_IMAGE_SUFFIXES
        if source_type == "setup-upload"
        else _SUPPORTED_IMAGE_SUFFIXES
    )
    image_files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in suffixes
    )
    grouped: dict[tuple[str, str], SampleRecord] = {}
    category_counter: Counter[str] = Counter()
    channel_counter: Counter[str] = Counter()
    for image_path in image_files:
        relative = image_path.relative_to(root)
        if not image_path.resolve().is_relative_to(root):
            raise DatasetInputError(
                f"Image points outside the dataset folder: {relative}"
            )
        folder = relative.parent.as_posix()
        category = (
            relative.parent.parts[-1] if relative.parent.parts else "uncategorized"
        )
        base_name, channel, metadata = parse_inspection_filename(image_path.name)
        metadata.defect_label = (
            category
            if category.lower()
            not in {"uncategorized", "good", "ok", "normal", "no defect"}
            else metadata.defect_label
        )
        key = (folder, base_name.casefold())
        if key not in grouped:
            grouped[key] = SampleRecord(
                id=_sample_id(folder, base_name),
                category=category,
                base_name=base_name,
                metadata=metadata,
                images={},
            )
            category_counter[category] += 1
        sample = grouped[key]
        if channel in sample.images:
            existing = sample.images[channel].relative_path
            label = channel.upper() if channel != "default" else "unidentified"
            raise DatasetInputError(
                f"Duplicate {label} illumination for {base_name}: {existing} and {relative}. "
                "Give each lens a unique name and each image its correct illumination suffix."
            )
        sample.images[channel] = ImageRecord(
            channel=channel,
            filename=image_path.name,
            absolute_path=str(image_path),
            relative_path=str(relative),
        )
        channel_counter[channel] += 1
    samples = list(grouped.values())
    samples.sort(
        key=lambda sample: (
            _position_from_name(sample.base_name, capacity) or capacity + 1,
            sample.base_name,
        )
    )
    for i, sample in enumerate(samples):
        # Queue position is assigned strictly by ingestion order. Filename
        # position metadata is informative only; it must not create holes or
        # make status dots complete out of sequence.
        sample.position = i % capacity + 1
        sample.wt_index = i // capacity + 1
    manifest = DatasetManifest(
        id=_dataset_id(str(root)),
        name=name or root.name,
        source_type=source_type,
        source_path=str(root),
        created_at=datetime.now(timezone.utc),
        sample_count=len(samples),
        image_count=len(image_files),
        categories=dict(category_counter),
        channels=dict(channel_counter),
        samples=samples,
    )
    if persist:
        save_manifest(manifest)
    return manifest


def manifest_path(dataset_id: str) -> Path:
    validate_dataset_id(dataset_id)
    folder = settings.storage_path / "catalogs"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{dataset_id}.json"


def save_manifest(manifest: DatasetManifest) -> None:
    replace_bytes(
        manifest_path(manifest.id), manifest.model_dump_json(indent=2).encode("utf-8")
    )


def _existing_manifest_path(dataset_id: str) -> Path:
    p = manifest_path(dataset_id)
    if not p.exists():
        raise FileNotFoundError(f"Unknown dataset: {dataset_id}")
    return p


def load_manifest(dataset_id: str) -> DatasetManifest:
    return manifest_cache.load(_existing_manifest_path(dataset_id))


def get_image_record(dataset_id: str, sample_id: str, channel: str) -> ImageRecord:
    return manifest_cache.image(_existing_manifest_path(dataset_id), sample_id, channel)


def list_samples(
    dataset_id: str, offset: int, limit: int, category: str | None
) -> dict:
    return manifest_cache.sample_page(
        _existing_manifest_path(dataset_id), offset, limit, category
    )


def list_manifests() -> list[DatasetManifest]:
    folder = settings.storage_path / "catalogs"
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for p in sorted(
        folder.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True
    ):
        try:
            out.append(manifest_cache.load(p))
        except Exception:
            pass
    return out


def list_manifest_summaries() -> list[dict]:
    """List metadata without copying/serializing every sample on cache hits."""
    folder = settings.storage_path / "catalogs"
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for path in sorted(
        folder.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True
    ):
        try:
            out.append(manifest_cache.summary(path))
        except (OSError, ValueError):
            # Keep the existing listing behavior for removed/corrupt catalogs.
            continue
    return out


def get_sample(manifest: DatasetManifest, sample_id: str) -> SampleRecord:
    for sample in manifest.samples:
        if sample.id == sample_id:
            return sample
    raise FileNotFoundError(f"Unknown sample: {sample_id}")
