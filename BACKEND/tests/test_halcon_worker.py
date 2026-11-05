"""Real spawn/timeout/crash tests with a fake bridge, never a native DLL."""

import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from app.core.config import settings
from app.engines.halcon_process import HalconWorkerBridge


class FakeNativeBridge:
    version = "fixture-halcon-worker"

    def __init__(self, library):
        if library == "startup-error":
            raise RuntimeError("fixture licence failure")
        self.calls = 0

    def inspect_lens(self, images):
        self.calls += 1
        if images.get("h") == "hang":
            time.sleep(60)
        if images.get("h") == "crash":
            os._exit(71)
        return {
            "status": "NOK",
            "defects": [{"name": "fixture", "confidence": 1}],
            "measurements": {"calls": self.calls},
            "channels": images,
        }


class HalconWorkerTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "LENS_DATA_DIR": temporary,
                    "STORAGE_ROOT": temporary,
                    "HALCON_BRIDGE_LIB": "",
                },
            )
        )
        self.stack.enter_context(patch.object(settings, "halcon_startup_timeout_s", 5))
        self.stack.enter_context(
            patch.object(settings, "halcon_request_timeout_s", 0.2)
        )

    def worker(self, library="fake"):
        worker = HalconWorkerBridge(library, factory=FakeNativeBridge)
        self.addCleanup(worker.close)
        return worker

    def test_persistent_worker_preserves_paths_output_and_warm_state(self):
        worker = self.worker()
        self.assertEqual(worker.version, "fixture-halcon-worker")
        pid = worker._process.pid
        paths = {channel: f"image.{channel}.tif" for channel in ("h", "d", "n", "p")}
        first = worker.inspect_lens(paths)
        second = worker.inspect_lens(paths)
        self.assertEqual(first["channels"], paths)
        self.assertEqual(first["status"], "NOK")
        self.assertEqual(second["measurements"]["calls"], 2)
        self.assertEqual(pid, worker._process.pid)

    def test_hung_native_process_fails_frame_and_restarts_only_on_next_call(self):
        worker = self.worker()
        previous = worker._process
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            worker.inspect_lens({"h": "hang"})
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(worker._process)
        self.assertTrue(previous._closed)
        result = worker.inspect_lens({"h": "next-frame"})
        self.assertEqual(result["measurements"]["calls"], 1)
        self.assertEqual(result["status"], "NOK")

    def test_crashed_process_is_reaped_and_does_not_return_false_ok(self):
        worker = self.worker()
        with self.assertRaises((EOFError, OSError, ConnectionError)):
            worker.inspect_lens({"h": "crash"})
        self.assertIsNone(worker._process)
        self.assertEqual(worker.inspect_lens({"h": "next"})["status"], "NOK")

    def test_startup_failure_is_propagated_and_close_is_idempotent(self):
        with self.assertRaisesRegex(RuntimeError, "fixture licence failure"):
            self.worker("startup-error")
        worker = self.worker()
        worker.close()
        worker.close()
        self.assertIsNone(worker._process)
