from __future__ import annotations

import re
from pathlib import Path

from app.models.datasets import FilenameMetadata

_METADATA = re.compile(
    r"^IMG_(?P<image_no>Im\d+)_"
    r"(?P<machine>M\d+)_"
    r"(?P<code>C[^_]+)_"
    r"F(?P<defect_label>.+?)_"
    r"(?P<u_index>U\d+)_"
    r"(?P<event_id>E\d+)_"
    r"(?P<io_code>IO[^_]+)_"
    r"(?P<tail_code>U[^.]+)$",
    re.IGNORECASE,
)

# These are dataset labels. Live camera serial assignments are independent.
_CHANNELS = {
    "1": "h",
    "2": "d",
    "3": "n",
    "4": "p",
    "b": "h",
    "h": "h",
    "d": "d",
    "n": "n",
    "p": "p",
}
_MARKER = re.compile(
    r"#(?P<number>[1-4])(?=$|[. _-])|[. _-](?P<letter>[bhdnp])(?=$|[. _-])",
    re.IGNORECASE,
)
_CAMERA_TAG = re.compile(r"_fj(?:-d\d+)?$", re.IGNORECASE)


def parse_inspection_filename(filename: str) -> tuple[str, str, FilenameMetadata]:
    stem = Path(filename).stem
    marker = None
    for candidate in _MARKER.finditer(stem):
        marker = candidate
    channel = "default"
    base_name = stem
    if marker is not None:
        # The rightmost token wins, including a suffix before the file extension.
        tag = (marker["number"] or marker["letter"]).lower()
        left = _CAMERA_TAG.sub("", stem[: marker.start()]).rstrip(". _-")
        right = stem[marker.end() :]
        base_name = (left + right).strip(". _-") or stem
        channel = _CHANNELS[tag]
    metadata = _METADATA.fullmatch(base_name)
    return (
        base_name,
        channel,
        FilenameMetadata(**(metadata.groupdict() if metadata else {})),
    )
