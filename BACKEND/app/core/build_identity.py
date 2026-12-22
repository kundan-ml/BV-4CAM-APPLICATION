"""Read embedded build identity without exposing local build paths."""

import json
import re
import sys
from functools import lru_cache
from pathlib import Path

BACKEND_API_VERSION = "1.0.0"
NOT_REPORTED = "Not reported"


@lru_cache(maxsize=1)
def build_identity() -> dict[str, str]:
    result = {"backend_api_version": BACKEND_API_VERSION}
    folder = getattr(sys, "_MEIPASS", None)
    if folder is None:
        return result
    try:
        value = json.loads(
            (Path(folder) / "build-identity.json").read_text(encoding="utf-8")
        )
    except (ValueError, OSError):
        return result
    patterns = {
        "application_version": r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?",
        "source_revision": r"[0-9a-f]{40}",
        "working_tree": r"clean|modified",
        "built_at": r"[0-9T:+.Z-]{15,40}",
    }
    for key, pattern in patterns.items():
        field = value.get(key) if isinstance(value, dict) else None
        if isinstance(field, str) and re.fullmatch(pattern, field):
            result[key] = field
    return result
