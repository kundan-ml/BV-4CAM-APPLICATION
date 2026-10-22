"""Recover already-staged image/metadata transfers without inventing files."""

import json
import shutil
from pathlib import Path

from PIL import Image

from app.core.config import settings
from app.services import system_state as state


def _flush_pending():
    r = state.STORAGE_RUNTIME
    spool = (settings.storage_path / "optimization_pending").resolve()
    remaining = []
    for entry in r.pending_images:
        source = Path(entry["source"]).resolve()
        if not source.is_relative_to(spool):
            raise ValueError("Invalid image storage staging path")
        target = Path(entry["destination"])
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.exists():
                shutil.move(str(source), str(target))
            elif target.is_file():
                # A previous transfer may have completed before journal saving.
                if target.suffix.lower() == ".json":
                    json.loads(target.read_text(encoding="utf-8"))
                else:
                    with Image.open(target) as image:
                        image.verify()
            else:
                raise FileNotFoundError(
                    "Pending image is missing from both staging and destination"
                )
        except (OSError, ValueError):
            remaining.append(entry)
    r.pending_images = remaining
    if remaining:
        raise OSError(
            "Some optimization images could not be transferred. Check the server storage path"
        )
