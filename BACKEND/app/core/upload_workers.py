"""Event-loop-owned admission tracking for uploads and history deletion.

Track before executor submission (including queued operations), and drain on
cancellation before releasing ownership. History clearing is synchronous while
holding the frame transaction, so it cannot race a newly admitted operation on
the same application loop after checking this counter.
"""

from collections.abc import Callable
from typing import ParamSpec, TypeVar

from fastapi import HTTPException

from app.core.config import settings
from app.core.workers import WorkLane, run_worker

P = ParamSpec("P")
T = TypeVar("T")
_active = 0


def active_upload_operations() -> int:
    return _active


async def run_upload(callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    global _active
    if _active >= settings.max_concurrent_imports:
        raise HTTPException(429, "Dataset import queue is full; retry shortly")
    _active += 1
    try:
        return await run_worker(WorkLane.UPLOAD, callback, *args, **kwargs)
    finally:
        _active -= 1
