"""Native pylon feature streams with a station identity comment.

Import extracts supported numeric features only. The raw stream is never
handed to SDK Load for arbitrary writes against the physical camera.
"""

import json
import re
from hashlib import sha256

from pydantic import ValidationError

from app.hardware.contracts import CameraError
from app.hardware.pylon_camera import CAMERA_FEATURES
from app.models.hardware import CameraParameters

MAXIMUM_BYTES = 512 * 1024
_MARKER = b"# BV4CAM camera "
_MAGIC = b"# {05D8C294-F295-4dfb-9D01-096BD04049F4}"
_NODE = re.compile(r"^[A-Za-z0-9_]+$")


def identified_stream(native: bytes, serial: str, model: str) -> bytes:
    if not native.startswith(_MAGIC):
        raise CameraError("pylon did not produce a recognized native feature stream")
    raw = native if native.endswith(b"\n") else native + b"\n"
    stamp = json.dumps(
        {"serial": serial, "model": model, "sha256": sha256(raw).hexdigest()}
    ).encode("ascii")
    result = raw + _MARKER + stamp + b"\n"
    if len(result) > MAXIMUM_BYTES:
        raise CameraError("Camera settings exceed the PFS size limit")
    return result


def imported_parameters(
    data: bytes, serial: str, model: str
) -> tuple[CameraParameters, list[str]]:
    if len(data) > MAXIMUM_BYTES or not data.startswith(_MAGIC):
        raise CameraError("Choose a valid native PFS file within the 512 KiB limit")
    raw, marker, stamp = data.rpartition(_MARKER)
    try:
        metadata = json.loads(stamp) if marker else None
    except (ValueError, UnicodeError) as error:
        raise CameraError("The PFS camera identity is invalid") from error
    if metadata != {
        "serial": serial,
        "model": model,
        "sha256": sha256(raw).hexdigest(),
    }:
        raise CameraError(
            "Use an unmodified BV 4CAM PFS export from this camera serial and model"
        )
    rows: dict[str, list[str]] = {}
    skipped = set()
    try:
        for line in raw.decode("utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            columns = line.split("\t")
            key = columns[0]
            if len(columns) < 2 or not _NODE.fullmatch(key):
                raise CameraError("The PFS contains a malformed feature line")
            if len(columns) == 2 or (
                len(columns) == 3
                and columns[1] == "{LineSelector=Line1}"
                and key in CAMERA_FEATURES["line_debouncer_time_us"]
            ):
                rows.setdefault(key, []).append(columns[-1])
            else:
                skipped.add(key)
        values = {}
        for key, aliases in CAMERA_FEATURES.items():
            chosen = next((name for name in aliases if name in rows), None)
            if chosen is None:
                continue
            tokens = rows.pop(chosen)
            if len(tokens) != 1:
                raise CameraError(f"The PFS has ambiguous values for {chosen}")
            values[key] = tokens[0]
        return CameraParameters.model_validate(values), sorted(skipped | set(rows))
    except (UnicodeError, ValidationError) as error:
        raise CameraError("The PFS contains invalid supported camera values") from error
