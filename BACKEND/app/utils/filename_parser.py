from __future__ import annotations

import re
from pathlib import Path

from app.models.datasets import FilenameMetadata

_PATTERN = re.compile(
    r"^IMG_(?P<image_no>Im\d+)_"
    r"(?P<machine>M\d+)_"
    r"(?P<code>C[^_]+)_"
    r"F(?P<defect_label>.+?)_"
    r"(?P<u_index>U\d+)_"
    r"(?P<event_id>E\d+)_"
    r"(?P<io_code>IO[^_]+)_"
    r"(?P<tail_code>U[^.]+)"
    r"\.(?P<channel>[^.]+)\.bmp$",
    re.IGNORECASE,
)

_TIFF_PATTERN = re.compile(
    r"^(?P<base>.+?)(?:#(?P<camera>[1-4]))\.(?:tif|tiff)$",
    re.IGNORECASE,
)

_TIFF_CHANNELS = {"1": "h", "2": "d", "3": "n", "4": "p"}


def parse_inspection_filename(filename: str) -> tuple[str, str, FilenameMetadata]:
    m = _PATTERN.match(filename)
    if m:
        data = m.groupdict()
        channel = data.pop("channel").lower()
        base_name = filename[: -(len(channel) + len(".bmp") + 1)]
        return base_name, channel, FilenameMetadata(**data)
    tiff = _TIFF_PATTERN.match(filename)
    if tiff:
        return (
            tiff.group("base"),
            _TIFF_CHANNELS[tiff.group("camera")],
            FilenameMetadata(),
        )
    lower = filename.lower()
    if lower.endswith(".bmp"):
        without_bmp = filename[:-4]
        if "." in without_bmp:
            base, channel = without_bmp.rsplit(".", 1)
            return base, channel.lower(), FilenameMetadata()
    return Path(filename).stem, "default", FilenameMetadata()
