"""Deterministic lane concurrency/lifecycle tests; no HALCON or ML runtime needed."""

from __future__ import annotations

import ast
import asyncio
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from app.core.engine_workers import EngineLane, EngineWorkers
from app.engines.registry import EngineRegistry


class EngineWorkerTests(unittest.TestCase):
    def setUp(self):
        self.workers = EngineWorkers()

    def tearDown(self):
        with self.workers.reset():
            pass

    def test_both_engines_overlap_on_distinct_persistent_threads_and_copy_context(self):
        barrier = threading.Barrier(2, timeout=3)
        context = ContextVar("frame", default="missing")
        context.set("lens-16")

        def call():
            barrier.wait()
            return threading.get_ident(), threading.current_thread().name, context.get()

        first = self.workers.run_pair(call, call)
        second = self.workers.run_pair(call, call)
        self.assertNotEqual(first[0].value[0], first[1].value[0])
        self.assertEqual(first[0].value[0], second[0].value[0])
        self.assertEqual(first[1].value[0], second[1].value[0])
        self.assertIn("bv4cam-rule-based", first[0].value[1])
        self.assertIn("bv4cam-ml", first[1].value[1])
        self.assertTrue(all(result.value[2] == "lens-16" for result in first))
        self.assertTrue(
            all(result.execution_ms >= 0 and result.queue_ms >= 0 for result in first)
        )

    def test_engine_lane_has_one_owner_and_a_bounded_submission_backlog(self):
        entered, release = threading.Event(), threading.Event()
        guard = threading.Lock()
        active = maximum = 0

        def call():
            nonlocal active, maximum
            with guard:
                active += 1
                maximum = max(maximum, active)
            entered.set()
            try:
                if not release.wait(3):
                    raise TimeoutError("test did not release ML")
                return threading.get_ident()
            finally:
                with guard:
                    active -= 1

        with ThreadPoolExecutor(max_workers=12) as callers:
            futures = [
                callers.submit(self.workers.run, EngineLane.ML, call) for _ in range(12)
            ]
            try:
                self.assertTrue(entered.wait(3))
                deadline = time.monotonic() + 3
                while (
                    self.workers.snapshot()["lanes"]["ml"]["waiting"] < 2
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.001)
                metrics = self.workers.snapshot()["lanes"]["ml"]
                self.assertEqual(metrics["running"], 1)
                self.assertLessEqual(metrics["queued"], 1)
                self.assertEqual(metrics["submitted"], 2)
                self.assertGreaterEqual(metrics["waiting"], 2)
            finally:
                release.set()
            identities = [future.result(3).value for future in futures]
        self.assertEqual(maximum, 1)
        self.assertEqual(len(set(identities)), 1)
        metrics = self.workers.snapshot()["lanes"]["ml"]
        self.assertEqual(
            (
                metrics["completed"],
                metrics["running"],
                metrics["queued"],
                metrics["waiting"],
            ),
            (12, 0, 0, 0),
        )

    def test_failure_drains_the_other_engine_before_releasing_the_frame(self):
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def rule():
            raise ValueError("HALCON test failure")

        def ml():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test did not release ML")
            done.set()

        with ThreadPoolExecutor(max_workers=1) as callers:
            pending = callers.submit(self.workers.run_pair, rule, ml)
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(pending.done())
                self.assertEqual(self.workers.snapshot()["active_frames"], 1)
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "HALCON test failure"):
                pending.result(3)
        self.assertTrue(done.is_set())
        self.assertEqual(self.workers.snapshot()["active_frames"], 0)

    def test_second_submit_failure_still_drains_the_first_accepted_engine(self):
        entered, release = threading.Event(), threading.Event()
        submit = self.workers._submit

        def rule():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test did not release HALCON")

        def broken_submit(lane, callback):
            if lane == EngineLane.ML:
                raise RuntimeError("Cannot submit ML")
            return submit(lane, callback)

        with (
            ThreadPoolExecutor(max_workers=1) as callers,
            patch.object(self.workers, "_submit", side_effect=broken_submit),
        ):
            pending = callers.submit(self.workers.run_pair, rule, lambda: None)
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(pending.done())
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "Cannot submit ML"):
                pending.result(3)

    def test_reset_drains_old_calls_and_holds_new_calls_until_model_cleanup_finishes(
        self,
    ):
        entered, release, cleaning, cleaned, next_call = (
            threading.Event() for _ in range(5)
        )

        def call():
            entered.set()
            if not release.wait(3):
                raise TimeoutError("test did not release engine")

        def reset():
            with self.workers.reset():
                cleaning.set()
                if not cleaned.wait(3):
                    raise TimeoutError("test did not finish model cleanup")

        with ThreadPoolExecutor(max_workers=3) as callers:
            old = callers.submit(self.workers.run, EngineLane.ML, call)
            self.assertTrue(entered.wait(3))
            closing = callers.submit(reset)
            try:
                deadline = time.monotonic() + 3
                while (
                    not self.workers.snapshot()["resetting"]
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.001)
                self.assertTrue(self.workers.snapshot()["resetting"])
                new = callers.submit(self.workers.run, EngineLane.ML, next_call.set)
                self.assertFalse(cleaning.is_set())
                release.set()
                self.assertTrue(cleaning.wait(3))
                self.assertFalse(next_call.is_set())
            finally:
                release.set()
                cleaned.set()
            old.result(3)
            closing.result(3)
            new.result(3)
        self.assertTrue(next_call.is_set())
        self.assertFalse(self.workers.snapshot()["resetting"])

    def test_recursive_dispatch_fails_instead_of_deadlocking(self):
        with self.assertRaisesRegex(RuntimeError, "recursively"):
            self.workers.run(
                EngineLane.ML, lambda: self.workers.run(EngineLane.ML, lambda: None)
            )
        with self.assertRaisesRegex(RuntimeError, "recursively"):

            def reset_in_worker():
                with self.workers.reset():
                    pass

            self.workers.run(EngineLane.RULE_BASED, reset_in_worker)

    def test_both_branch_errors_are_preserved(self):
        def rule():
            raise ValueError("native failure")

        def ml():
            raise RuntimeError("ML failure")

        with self.assertRaises(ExceptionGroup) as failure:
            self.workers.run_pair(rule, ml)
        self.assertEqual(
            [str(error) for error in failure.exception.exceptions],
            ["native failure", "ML failure"],
        )
        self.assertEqual(self.workers.snapshot()["active_frames"], 0)

    def test_server_entrypoint_does_not_inherit_multiple_station_processes(self):
        source = ast.parse((Path(__file__).parents[1] / "run.py").read_text())
        call = next(
            node
            for node in ast.walk(source)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
        )
        workers = next(item.value for item in call.keywords if item.arg == "workers")
        self.assertIsInstance(workers, ast.Constant)
        self.assertEqual(workers.value, 1)

    def test_registry_attempts_all_closes_and_retains_failures_for_safe_retry(self):
        registry = EngineRegistry()
        bad, good = Mock(), Mock()
        bad.close.side_effect = [OSError("test close failure"), None]
        registry.register("bad", lambda: bad)
        registry.register("good", lambda: good)
        registry.get("bad")
        registry.get("good")
        with patch("app.engines.registry.engine_workers", self.workers):
            try:
                with self.assertRaises(ExceptionGroup):
                    registry.close()
                good.close.assert_called_once()
                self.assertIsNotNone(self.workers.snapshot()["cleanup_error"])
                with self.assertRaisesRegex(RuntimeError, "cleanup was incomplete"):
                    self.workers.run(EngineLane.ML, lambda: None)
            finally:
                registry.close()
        self.assertIsNone(self.workers.snapshot()["cleanup_error"])
        self.assertEqual(bad.close.call_count, 2)
        self.assertEqual(good.close.call_count, 1)
        self.assertEqual(
            self.workers.run(EngineLane.ML, lambda: "recovered").value, "recovered"
        )


class EngineCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_frame_waits_for_both_branches_and_preserves_commit_order(
        self,
    ):
        from app.services.frame_inspection import frame_transaction, run_frame_step

        workers = EngineWorkers()
        entered = [threading.Event(), threading.Event()]
        release = [threading.Event(), threading.Event()]
        events = []

        def branch(index):
            entered[index].set()
            if not release[index].wait(3):
                raise TimeoutError("test did not release engine")
            events.append(f"finished-{index}")

        async def first():
            async with frame_transaction():
                await run_frame_step(
                    workers.run_pair, lambda: branch(0), lambda: branch(1)
                )
                events.append("must-not-commit-cancelled-frame")

        async def next_frame():
            async with frame_transaction():
                events.append("next-frame")

        task = asyncio.create_task(first())
        following = None
        try:
            for _ in range(1000):
                if all(event.is_set() for event in entered):
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(all(event.is_set() for event in entered))
            task.cancel()
            following = asyncio.create_task(next_frame())
            release[0].set()
            await asyncio.sleep(0.02)
            self.assertFalse(task.done())
            self.assertNotIn("next-frame", events)
            task.cancel()
            release[1].set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await following
            self.assertEqual(events[-1], "next-frame")
            self.assertNotIn("must-not-commit-cancelled-frame", events)
        finally:
            for event in release:
                event.set()
            await asyncio.gather(
                task, *([following] if following else []), return_exceptions=True
            )
            with workers.reset():
                pass

    async def test_model_cleanup_error_does_not_skip_recording_or_executor_shutdown(
        self,
    ):
        from app import main

        calls = []

        async def stop():
            calls.append("jobs")

        def fail():
            calls.append("models")
            raise OSError("test model cleanup failure")

        with (
            patch.object(main, "stop_jobs", AsyncMock(side_effect=stop)),
            patch.object(main.engines, "close", side_effect=fail),
            patch.object(
                main.storage_service,
                "shutdown_recording",
                side_effect=lambda: calls.append("recording"),
            ),
            patch.object(
                main, "shutdown_workers", side_effect=lambda: calls.append("executors")
            ),
        ):
            with self.assertRaises(ExceptionGroup):
                await main.shutdown_inspection_runtime()
        self.assertEqual(calls, ["jobs", "models", "recording", "executors"])
