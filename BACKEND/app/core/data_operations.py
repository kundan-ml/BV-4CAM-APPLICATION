"""Own archive IO without holding the lens/frame transaction during disk work."""

from collections.abc import Callable
from typing import ParamSpec, TypeVar

from app.core.workers import WorkLane, run_worker

P = ParamSpec("P")
T = TypeVar("T")
_active = 0


def active_data_operations() -> int:
    return _active


async def run_data_io(callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    global _active
    _active += 1
    try:
        return await run_worker(WorkLane.IO, callback, *args, **kwargs)
    finally:
        _active -= 1
