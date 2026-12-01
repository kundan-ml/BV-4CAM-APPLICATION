"""Resolve station output folders without relocating private application state."""

import shutil
import tempfile
from pathlib import Path

from app.core.config import settings
from app.core.identifiers import validate_dataset_id
from app.core.storage_budget import ensure_storage_space
from app.models.datasets import SampleRecord
from app.services import system_state as state


def validate_output_directory(value: str) -> str:
    if not value:
        return ""
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(
            "Enter an absolute storage location on the inspection computer"
        )
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=path):
        pass
    return str(path)


def output_folder(category: str, legacy: str | None = None) -> Path:
    root = state.SYSTEM_SETTINGS.output_directory
    return (
        Path(root) / category if root else settings.storage_path / (legacy or category)
    )


def save_inspection_images(dataset_id: str, sample: SampleRecord) -> None:
    """Preserve the inspected originals from uploaded and local-path datasets."""
    if not state.SYSTEM_SETTINGS.output_directory:
        return
    target = (
        output_folder("Inspection Images")
        / validate_dataset_id(dataset_id)
        / validate_dataset_id(sample.id)
    )
    sources = {
        channel: Path(image.absolute_path) for channel, image in sample.images.items()
    }
    save_image_set(target, sources)


def save_image_set(target: Path, images: dict[str, Path]) -> None:
    if target.is_dir():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".images-", dir=target.parent) as directory:
        stage = Path(directory) / "images"
        stage.mkdir()
        for channel, source in images.items():
            safe_channel = channel if channel in {"h", "d", "n", "p"} else "other"
            destination = stage / safe_channel / source.name
            destination.parent.mkdir(exist_ok=True)
            ensure_storage_space(destination.parent, source.stat().st_size)
            shutil.copy2(source, destination)
        stage.rename(target)
