"""Bounded synchronous engine lanes beneath the ordered frame coordinator.

Detection, classification and rule-based calls each have a persistent thread.
Parallel branches drain before temporary inputs are removed or another frame commits.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

T = TypeVar("T")


class EngineLane(str, Enum):
    RULE_BASED = "rule-based"
    ML = "ml"
    CLASSIFICATION = "classification"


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
        self,
        rule: Callable[[], T],
        ml: Callable[[], T],
        *,
        ml_lane: EngineLane = EngineLane.ML,
    ) -> tuple[EngineCall[T], EngineCall[T]]:
        calls = self.run_parallel({EngineLane.RULE_BASED: rule, ml_lane: ml})
        return calls[EngineLane.RULE_BASED], calls[ml_lane]

    def run_parallel(
        self, branches: Mapping[EngineLane, Callable[[], T]]
    ) -> dict[EngineLane, EngineCall[T]]:
        with self._request():
            accepted: dict[EngineLane, Future[EngineCall[T]]] = {}
            try:
                for lane, callback in branches.items():
                    accepted[lane] = self._submit(lane, callback)
                # All branches own the source images until they complete.
                wait(accepted.values())
                failures = [
                    error
                    for future in accepted.values()
                    if (error := future.exception()) is not None
                ]
                if len(failures) > 1:
                    raise BaseExceptionGroup(
                        "Multiple inspection models failed", failures
                    )
                return {lane: future.result() for lane, future in accepted.items()}
            finally:
                # Also drain accepted work if another submission fails.
                wait(accepted.values())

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
