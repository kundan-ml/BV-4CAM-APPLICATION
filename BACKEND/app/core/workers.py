"""Bounded, purpose-specific workers for the single-process desktop backend.

Native inference and result commits never compete for the same executor.
Recording commits accept small durable queue records, not image exports. The
separate low-priority image writer never occupies this result-commit lane.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from enum import Enum
from functools import partial
from threading import Lock
from typing import Callable, ParamSpec, TypeVar
from weakref import WeakKeyDictionary

P = ParamSpec("P")
T = TypeVar("T")


class WorkLane(str, Enum):
    INFERENCE = "inference"
    RECORDING = "recording"
    ANALYSIS = "analysis"
    IO = "io"
    UPLOAD = "upload"
    AUTH = "auth"
    MAINTENANCE = "maintenance"
    CAMERA = "camera"


# One native engine and one ordered recording writer; bounded image/IO work.
_SIZES = {
    WorkLane.INFERENCE: 1,
    WorkLane.RECORDING: 1,
    WorkLane.ANALYSIS: 2,
    WorkLane.IO: 2,
    WorkLane.UPLOAD: 2,
    WorkLane.AUTH: 2,
    WorkLane.MAINTENANCE: 1,
    WorkLane.CAMERA: 1,
}
_executors: dict[WorkLane, ThreadPoolExecutor] = {}
_guard = Lock()
_slots: WeakKeyDictionary = WeakKeyDictionary()


async def run_worker(
    lane: WorkLane, callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    loop = asyncio.get_running_loop()
    gates = _slots.setdefault(loop, {})
    # Backpressure before submitting to the executor's otherwise unbounded queue.
    gate = gates.setdefault(lane, asyncio.Semaphore(_SIZES[lane] * 2))
    async with gate:
        with _guard:
            executor = _executors.get(lane)
            if executor is None:
                executor = ThreadPoolExecutor(
                    max_workers=_SIZES[lane], thread_name_prefix=f"bv4cam-{lane.value}"
                )
                _executors[lane] = executor
        context = copy_context()
        worker = loop.run_in_executor(
            executor, context.run, partial(callback, *args, **kwargs)
        )
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(worker)
                break
            except asyncio.CancelledError:
                if worker.cancelled():
                    raise
                cancelled = True
            except Exception as error:
                # Cancellation must still terminate a maintenance/job producer
                # if its drained worker fails; otherwise its catch/log loop
                # could consume the exception and run forever during shutdown.
                if cancelled:
                    raise asyncio.CancelledError() from error
                raise
        if cancelled:
            raise asyncio.CancelledError()
        return result


def shutdown_workers() -> None:
    """Call after stopping producers; let every accepted file/native write finish."""
    with _guard:
        executors = list(_executors.values())
        _executors.clear()
    for executor in executors:
        executor.shutdown(wait=True, cancel_futures=False)
    _slots.clear()
