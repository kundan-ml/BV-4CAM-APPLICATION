"""Full-resolution previews and small, reusable WT image thumbnails.

Original inspection images are never modified. Variant filenames include the
source signature so a replacement image cannot reuse a stale browser/disk asset.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import Literal, Mapping

from PIL import Image

from app.core.config import settings
from app.services.catalog import load_manifest, manifest_path

PreviewFormat = Literal["png", "webp"]
_MANIFEST_CACHE_LIMIT = 16
_MANIFEST_LOCK = Lock()
_VARIANT_LOCKS = tuple(Lock() for _ in range(64))
_CACHE_VERSION = "1"


@dataclass(frozen=True)
class _ManifestImages:
    signature: tuple[int, int, int]
    samples: Mapping[str, Mapping[str, Path]]


_MANIFEST_CACHE: OrderedDict[Path, _ManifestImages] = OrderedDict()


def _signature(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


def _source_image(dataset_id: str, sample_id: str, channel: str) -> Path:
    """Cache an immutable lookup, not shared mutable Pydantic manifests."""
    path = manifest_path(dataset_id)
    try:
        signature = _signature(path)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Unknown dataset: {dataset_id}") from exc

    with _MANIFEST_LOCK:
        cached = _MANIFEST_CACHE.get(path)
        if cached is None or cached.signature != signature:
            manifest = load_manifest(dataset_id)
            samples = MappingProxyType(
                {
                    sample.id: MappingProxyType(
                        {
                            name: Path(image.absolute_path)
                            for name, image in sample.images.items()
                        }
                    )
                    for sample in manifest.samples
                }
            )
            cached = _ManifestImages(signature=signature, samples=samples)
            _MANIFEST_CACHE[path] = cached
            while len(_MANIFEST_CACHE) > _MANIFEST_CACHE_LIMIT:
                _MANIFEST_CACHE.popitem(last=False)
        _MANIFEST_CACHE.move_to_end(path)
        sample = cached.samples.get(sample_id)
        if sample is None:
            raise FileNotFoundError(f"Unknown sample: {sample_id}")
        source = sample.get(channel)
        if source is None:
            raise FileNotFoundError("Channel not found")
        return source


def _variant_path(
    folder: Path,
    source: Path,
    sample_id: str,
    channel: str,
    width: int,
    image_format: PreviewFormat,
) -> Path:
    signature = _signature(source)
    key = f"{_CACHE_VERSION}|{source.resolve()}|{signature}|{width}|{image_format}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:20]
    return folder / f"{sample_id}_{channel}_{width}_{digest}.{image_format}"


def get_image_preview(
    dataset_id: str,
    sample_id: str,
    channel: str,
    *,
    width: int = 0,
    image_format: PreviewFormat = "png",
) -> Path:
    """Return a cached preview; width bounds both sides, 0 retains full size."""
    if not 0 <= width <= 1024:
        raise ValueError("Preview width must be between 0 and 1024")
    if image_format not in {"png", "webp"}:
        raise ValueError("Preview format must be png or webp")

    source = _source_image(dataset_id, sample_id, channel)
    folder = settings.storage_path / "previews" / dataset_id
    folder.mkdir(parents=True, exist_ok=True)
    target = _variant_path(folder, source, sample_id, channel, width, image_format)
    if target.is_file():
        return target

    # Bounded striped locks avoid duplicate generation within this process.
    # Atomic replacement also protects readers when multiple workers generate
    # the same variant independently.
    lock_index = int(hashlib.sha256(str(target).encode()).hexdigest()[:8], 16) % len(
        _VARIANT_LOCKS
    )
    with _VARIANT_LOCKS[lock_index]:
        target = _variant_path(folder, source, sample_id, channel, width, image_format)
        if target.is_file():
            return target

        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".preview-", suffix=f".{image_format}", dir=folder
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with Image.open(source) as image:
                if width or image_format == "webp":
                    # Browser thumbnails need an 8-bit display image, whereas
                    # the default PNG retains the TIFF's original bit depth.
                    if image.mode.startswith("I;16") or image.mode == "I":
                        image = (
                            image.convert("I")
                            .point(lambda value: value / 256)
                            .convert("L")
                        )
                    if width:
                        image.thumbnail(
                            (width, width), Image.Resampling.LANCZOS, reducing_gap=3.0
                        )
                    if image_format == "webp" and image.mode not in {"RGB", "RGBA"}:
                        image = image.convert(
                            "RGBA" if "transparency" in image.info else "RGB"
                        )

                if image_format == "webp":
                    image.save(temporary, "WEBP", quality=84, method=2)
                else:
                    image.save(temporary, "PNG")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target
