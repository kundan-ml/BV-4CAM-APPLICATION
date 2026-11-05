"""Bounded synchronous engine lanes beneath the ordered frame coordinator.

One persistent thread owns rule-based calls and another owns ML calls. Parallel
branches always drain together, including on failure; temporary image paths must
not be removed and the next frame must not commit while a branch still runs.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

T = TypeVar("T")
U = TypeVar("U")


class EngineLane(str, Enum):
    RULE_BASED = "rule-based"
    ML = "ml"


@dataclass(frozen=True)
class EngineCall(Generic[T]):
    value: T
    execution_ms: float
    queue_ms: float


@dataclass
class _Metrics:
    submitted: int = 0
    completed: int = 0
    failed: int = 0
    running: int = 0
    queued: int = 0
    waiting: int = 0
    last_execution_ms: float = 0.0
    last_queue_ms: float = 0.0


class EngineWorkers:
    def __init__(self):
        self._condition = threading.Condition()
        self._local = threading.local()
        self._resetting = False
        self._cleanup_error: str | None = None
        self._active = 0
        self._pools: dict[EngineLane, ThreadPoolExecutor] = {}
        # One running + one queued call per engine, never an unbounded executor
        # backlog. Waiting callers remain on the existing coordinator lane.
        self._permits = {lane: threading.BoundedSemaphore(2) for lane in EngineLane}
        self._metrics = {lane: _Metrics() for lane in EngineLane}

    def _assert_coordinator(self):
        if getattr(self._local, "engine_thread", False):
            raise RuntimeError(
                "An engine worker cannot recursively dispatch or reset engine workers"
            )

    @contextmanager
    def _request(self) -> Iterator[None]:
        self._assert_coordinator()
        with self._condition:
            self._condition.wait_for(lambda: not self._resetting)
            if self._cleanup_error:
                raise RuntimeError(
                    "Inspection engine cleanup was incomplete; restart the backend before inspecting again"
                )
            self._active += 1
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def _submit(
        self, lane: EngineLane, callback: Callable[[], T]
    ) -> Future[EngineCall[T]]:
        submitted = time.perf_counter()
        with self._condition:
            self._metrics[lane].waiting += 1
        try:
            self._permits[lane].acquire()
        except BaseException:
            with self._condition:
                self._metrics[lane].waiting -= 1
            raise
        with self._condition:
            metrics = self._metrics[lane]
            metrics.waiting -= 1
            metrics.submitted += 1
            metrics.queued += 1
            pool = self._pools.get(lane)
            if pool is None:
                pool = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix=f"bv4cam-{lane.value}"
                )
                self._pools[lane] = pool
        context = copy_context()

        def invoke() -> EngineCall[T]:
            started = time.perf_counter()
            queue_ms = (started - submitted) * 1000
            with self._condition:
                metrics.queued -= 1
                metrics.running += 1
            self._local.engine_thread = True
            failed = False
            try:
                value = context.run(callback)
                return EngineCall(
                    value, (time.perf_counter() - started) * 1000, queue_ms
                )
            except BaseException:
                failed = True
                raise
            finally:
                self._local.engine_thread = False
                with self._condition:
                    metrics.running -= 1
                    metrics.failed += int(failed)
                    metrics.completed += int(not failed)
                    metrics.last_execution_ms = (time.perf_counter() - started) * 1000
                    metrics.last_queue_ms = queue_ms

        try:
            future = pool.submit(invoke)
        except BaseException:
            with self._condition:
                metrics.queued -= 1
                metrics.failed += 1
            self._permits[lane].release()
            raise
        future.add_done_callback(lambda _: self._permits[lane].release())
        return future

    def run(self, lane: EngineLane, callback: Callable[[], T]) -> EngineCall[T]:
        with self._request():
            future = self._submit(lane, callback)
            try:
                return future.result()
            finally:
                wait([future])

    def run_pair(
        self, rule: Callable[[], T], ml: Callable[[], U]
    ) -> tuple[EngineCall[T], EngineCall[U]]:
        with self._request():
            native = self._submit(EngineLane.RULE_BASED, rule)
            accepted = [native]
            try:
                learning = self._submit(EngineLane.ML, ml)
                accepted.append(learning)
                # Do not fail fast: both callbacks still own their source images.
                wait([native, learning])
                failures = [
                    future.exception()
                    for future in (native, learning)
                    if future.exception() is not None
                ]
                if len(failures) > 1:
                    raise BaseExceptionGroup(
                        "Rule-based and ML inspection both failed", failures
                    )
                return native.result(), learning.result()
            finally:
                # Also drain the accepted first branch if the second submit fails.
                wait(accepted)

    @contextmanager
    def reset(self) -> Iterator[None]:
        """Quiesce calls while models close; then permit lazy clean restart.

        Registry lookups run *inside* each request/worker, so blocked requests
        cannot retain stale model instances across this reset boundary.
        """
        self._assert_coordinator()
        with self._condition:
            self._condition.wait_for(lambda: not self._resetting)
            self._resetting = True
        try:
            with self._condition:
                self._condition.wait_for(lambda: self._active == 0)
                pools = list(self._pools.values())
                self._pools.clear()
            for pool in pools:
                pool.shutdown(wait=True, cancel_futures=False)
            yield
        except BaseException as error:
            with self._condition:
                self._cleanup_error = f"Engine cleanup failed ({type(error).__name__}); retry cleanup or restart the backend"
            raise
        else:
            with self._condition:
                self._cleanup_error = None
        finally:
            with self._condition:
                self._resetting = False
                self._condition.notify_all()

    def snapshot(self) -> dict[str, object]:
        with self._condition:
            return {
                "active_frames": self._active,
                "resetting": self._resetting,
                "cleanup_error": self._cleanup_error,
                "lanes": {
                    lane.value: {
                        "workers": 1,
                        "capacity": 2,
                        "submitted": item.submitted,
                        "completed": item.completed,
                        "failed": item.failed,
                        "running": item.running,
                        "queued": item.queued,
                        "waiting": item.waiting,
                        "last_execution_ms": round(item.last_execution_ms, 3),
                        "last_queue_ms": round(item.last_queue_ms, 3),
                    }
                    for lane, item in self._metrics.items()
                },
            }


engine_workers = EngineWorkers()
