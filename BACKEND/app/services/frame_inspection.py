"""Serialize a whole four-illumination frame, including its result commit.

Folder jobs and individual API requests share this boundary. HALCON's native
mutex protects execution; this lock also protects the save/storage/live-result
steps that must finish before the next frame starts on this backend worker.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import ParamSpec, TypeVar
from weakref import WeakKeyDictionary


P = ParamSpec("P")
T = TypeVar("T")
_FRAME_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


@asynccontextmanager
async def frame_transaction() -> AsyncIterator[None]:
    # Test clients may use separate event loops. Never reuse an asyncio lock
    # bound to a closed loop; the production server uses one loop per worker.
    loop = asyncio.get_running_loop()
    lock = _FRAME_LOCKS.setdefault(loop, asyncio.Lock())
    async with lock:
        yield


async def run_frame_step(callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Finish an executing native/storage step before propagating cancellation.

    Cancelling to_thread cannot stop its OS thread. Releasing the transaction
    or deleting uploaded temporary images while that thread runs would let the
    next frame overtake it, or remove files still in use by HALCON.
    """
    worker = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(worker)
            break
        except asyncio.CancelledError:
            if worker.cancelled():
                raise
            cancelled = True
            # A second cancellation must also wait for the same worker.
    if cancelled:
        raise asyncio.CancelledError()
    return result
