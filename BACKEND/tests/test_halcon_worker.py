"""Real spawn/timeout/crash tests with a fake bridge, never a native DLL."""

import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.engines.halcon_process import HalconWorkerBridge


class FakeNativeBridge:
    def __init__(self, library):
        self.library = library
        if library == "startup-error":
            raise RuntimeError("fixture licence failure")
        if library == "startup-hang":
            time.sleep(60)
        if library == "startup-crash":
            os._exit(73)
        self.calls = 0

    @property
    def version(self):
        if self.library == "version-hang":
            time.sleep(60)
        return "fixture-halcon-worker"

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


def progress_only_worker(connection, library, configuration, factory):
    """Importable spawn fixture: valid progress cannot renew startup's deadline."""
    try:
        for _ in range(100):
            connection.send_bytes(
                json.dumps({"stage": "checking-halcon-runtime"}).encode()
            )
            time.sleep(0.04)
        connection.send_bytes(
            json.dumps({"ready": True, "version": "too-late"}).encode()
        )
    finally:
        connection.close()


class HalconWorkerTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.directory = Path(temporary)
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
        with self.assertRaisesRegex(
            TimeoutError, "HALCON worker timed out; this frame was not completed"
        ) as raised:
            worker.inspect_lens({"h": "hang"})
        self.assertNotIn("startup", str(raised.exception).lower())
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

    def test_startup_hang_names_initialization_not_an_uncompleted_frame(self):
        with patch.object(settings, "halcon_startup_timeout_s", 2):
            worker = HalconWorkerBridge.__new__(HalconWorkerBridge)
            self.addCleanup(worker.close)
            started = time.monotonic()
            with self.assertRaisesRegex(
                TimeoutError, "HALCON startup timed out.*initializing-native-bridge"
            ) as raised:
                worker.__init__("startup-hang", factory=FakeNativeBridge)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIn("halcon-worker.log", str(raised.exception))
        self.assertIn("No image was inspected", str(raised.exception))
        self.assertNotIn("this frame was not completed", str(raised.exception))
        self.assertIsNone(worker._process)
        self.assertIsNone(worker._pipe)
        worker.close()
        diagnostic = (self.directory / "logs" / "halcon-worker.log").read_text()
        self.assertIn("initializing-native-bridge", diagnostic)
        self.assertIn("HALCON startup timed out", diagnostic)

    def test_version_stall_reports_the_distinct_reading_version_phase(self):
        with patch.object(settings, "halcon_startup_timeout_s", 2):
            worker = HalconWorkerBridge.__new__(HalconWorkerBridge)
            self.addCleanup(worker.close)
            with self.assertRaisesRegex(
                TimeoutError, "HALCON startup timed out.*reading-native-version"
            ):
                worker.__init__("version-hang", factory=FakeNativeBridge)
        self.assertIsNone(worker._process)
        self.assertIsNone(worker._pipe)
        diagnostic = (self.directory / "logs" / "halcon-worker.log").read_text()
        self.assertIn("reading-native-version", diagnostic)

    def test_startup_crash_is_reported_promptly_with_exit_code_and_reaped(self):
        worker = HalconWorkerBridge.__new__(HalconWorkerBridge)
        self.addCleanup(worker.close)
        started = time.monotonic()
        with patch.object(settings, "halcon_startup_timeout_s", 20):
            with self.assertRaisesRegex(ConnectionError, "73"):
                worker.__init__("startup-crash", factory=FakeNativeBridge)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIsNone(worker._process)
        self.assertIsNone(worker._pipe)
        worker.close()

    def test_original_licence_failure_is_logged_without_reading_licence_contents(self):
        licence = self.directory / "private-runtime-licence.dat"
        private_contents = "fixture-secret-licence-contents-do-not-log"
        licence.write_text(private_contents)
        with patch.object(settings, "halcon_license_file", str(licence)):
            with self.assertRaisesRegex(RuntimeError, "fixture licence failure"):
                self.worker("startup-error")
        diagnostic = (self.directory / "logs" / "halcon-worker.log").read_text()
        self.assertIn("initializing-native-bridge", diagnostic)
        self.assertIn("fixture licence failure", diagnostic)
        self.assertNotIn(private_contents, diagnostic)
        self.assertFalse((self.directory / "catalogs").exists())
        self.assertFalse((self.directory / "results").exists())

    def test_progress_messages_do_not_extend_absolute_startup_deadline(self):
        worker = HalconWorkerBridge.__new__(HalconWorkerBridge)
        self.addCleanup(worker.close)
        started = time.monotonic()
        with (
            patch.object(settings, "halcon_startup_timeout_s", 1.5),
            patch("app.engines.halcon_process._worker", progress_only_worker),
        ):
            with self.assertRaisesRegex(
                TimeoutError, "HALCON startup timed out.*checking-halcon-runtime"
            ):
                worker.__init__("fake", factory=FakeNativeBridge)
        self.assertLess(time.monotonic() - started, 4)
        self.assertIsNone(worker._process)
        self.assertIsNone(worker._pipe)
