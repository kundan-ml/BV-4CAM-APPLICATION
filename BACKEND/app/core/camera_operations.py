"""Event-loop-owned manual camera inspection admission, shared with batch jobs."""

from contextlib import contextmanager

from fastapi import HTTPException

_active = False


def camera_inspection_active() -> bool:
    return _active


@contextmanager
def camera_inspection():
    global _active
    if _active:
        raise HTTPException(409, "A camera inspection is already in progress")
    _active = True
    try:
        yield
    finally:
        _active = False
