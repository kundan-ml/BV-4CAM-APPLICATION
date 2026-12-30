"""Real subprocess IPC regressions with a disposable standard-library worker."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.engines.ml_process import MLWorker

SCRIPT = r"""
import json,os,sys,time
from pathlib import Path
prefix="BV4CAM_ML_RESULT "
for line in sys.stdin:
    paths=json.loads(line)["images"]
    command=paths.get("command","echo")
    if command=="hang":
        Path(paths["ready"]).touch()
        time.sleep(600)
    elif command=="crash":
        os._exit(7)
    elif command=="malformed":
        print(prefix+"[]",flush=True)
    elif command=="oversized":
        print(prefix+"x"*2048,flush=True)
    elif command=="flood":
        for _ in range(8): print(prefix+json.dumps({"error":"unsolicited"}),flush=True)
        time.sleep(600)
    else:
        time.sleep(.01)
        print(prefix+json.dumps({"result":{"status":"OK","defects":[],"pid":os.getpid(),"token":paths.get("token")}}),flush=True)
"""


class MLWorkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ml-ipc-lifecycle-")
        self.root = Path(self.temp.name)
        self.script = self.root / "worker.py"
        self.script.write_text(SCRIPT, encoding="utf-8")
        self.data = patch(
            "app.engines.ml_process.data_directory", return_value=self.root
        )
        self.resource = patch(
            "app.engines.ml_process.resource_file", return_value=self.script
        )
        self.data.start()
        self.resource.start()
        self.workers = []

    def tearDown(self):
        for worker in self.workers:
            worker.close()
        self.resource.stop()
        self.data.stop()
        self.temp.cleanup()

    def worker(self):
        result = MLWorker(sys.executable)
        self.workers.append(result)
        return result

    def wait_for(self, callback):
        deadline = time.monotonic() + 5
        while not callback() and time.monotonic() < deadline:
            time.sleep(0.002)
        self.assertTrue(callback())

    def test_concurrent_callers_cannot_consume_another_lens_reply(self):
        worker = self.worker()
        with ThreadPoolExecutor(max_workers=8) as callers:
            results = list(
                callers.map(
                    lambda index: worker.inspect({"token": str(index)}, 5), range(16)
                )
            )
        self.assertEqual(
            [result["token"] for result in results], list(map(str, range(16)))
        )
        self.assertEqual({result["pid"] for result in results}, {worker.process.pid})
        self.assertTrue(worker.is_alive)
        worker.close()
        worker.close()
        self.assertFalse(worker.reader.is_alive())
        self.assertIsNotNone(worker.process.poll())

    def test_hung_worker_times_out_and_no_reader_or_process_is_orphaned(self):
        worker = self.worker()
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            worker.inspect({"command": "hang", "ready": str(self.root / "ready")}, 0.1)
        self.assertFalse(worker.is_alive)
        self.assertFalse(worker.reader.is_alive())
        self.assertIsNotNone(worker.process.poll())

    def test_close_unblocks_an_active_request(self):
        worker = self.worker()
        ready = self.root / "ready"
        with ThreadPoolExecutor(max_workers=1) as caller:
            pending = caller.submit(
                worker.inspect, {"command": "hang", "ready": str(ready)}, 30
            )
            self.wait_for(ready.exists)
            worker.close()
            with self.assertRaises(RuntimeError):
                pending.result(3)
        self.assertFalse(worker.reader.is_alive())

    def test_full_reply_queue_cannot_prevent_shutdown(self):
        worker = self.worker()
        worker.process.stdin.write(json.dumps({"images": {"command": "flood"}}) + "\n")
        worker.process.stdin.flush()
        self.wait_for(worker.replies.full)
        worker.close()
        self.assertFalse(worker.reader.is_alive())
        self.assertIsNotNone(worker.process.poll())

    def test_crash_malformed_or_oversized_replies_fail_explicitly(self):
        for command in ("crash", "malformed", "oversized"):
            with (
                self.subTest(command=command),
                patch("app.engines.ml_process.MAX_REPLY_BYTES", 1024),
            ):
                worker = self.worker()
                with self.assertRaises(RuntimeError):
                    worker.inspect({"command": command}, 5)
                self.assertFalse(worker.is_alive)
                self.assertIsNotNone(worker.process.poll())
                self.assertFalse(worker.reader.is_alive())

    def test_detection_and_classification_replace_a_dead_worker_before_the_next_frame(
        self,
    ):
        from app.engines.classification import ClassificationEngine
        from app.engines.yolov8 import YoloV8Engine

        config = SimpleNamespace(
            python_executable=sys.executable, worker_timeout_seconds=5, tiled=False
        )
        for engine_type, module, loader in (
            (YoloV8Engine, "app.engines.yolov8", "load_ml_config"),
            (
                ClassificationEngine,
                "app.engines.classification",
                "load_classification_config",
            ),
        ):
            with (
                self.subTest(engine=engine_type.__name__),
                patch(f"{module}.{loader}", return_value=config),
            ):
                engine = engine_type()
                try:
                    first = engine.inspect_lens({"token": "first"})
                    engine._worker.close()
                    second = engine.inspect_lens({"token": "next"})
                    self.assertEqual(
                        (first["token"], second["token"]), ("first", "next")
                    )
                    self.assertNotEqual(first["pid"], second["pid"])
                finally:
                    engine.close()
                self.assertIsNone(engine._worker)

    def test_yolo_reapplies_cpu_thread_limit_after_framework_device_setup(self):
        from app.engines.ml_config import MLConfig
        from app.engines.yolov8 import YoloV8Engine

        source = Path(__file__).parents[1] / "config/ml-inspection.json"
        weights = self.root / "trusted.pt"
        weights.write_bytes(b"fixture")
        config = MLConfig.model_validate(
            {
                **json.loads(source.read_text()),
                "model_path": str(weights),
                "cpu_threads": 3,
            }
        )
        model = Mock()
        model.names = dict(enumerate(config.class_order))
        torch = SimpleNamespace(
            cuda=SimpleNamespace(is_available=lambda: False), set_num_threads=Mock()
        )
        cv2 = SimpleNamespace(setNumThreads=Mock())
        with (
            patch.dict("os.environ"),
            patch.dict(
                sys.modules,
                {
                    "torch": torch,
                    "cv2": cv2,
                    "ultralytics": SimpleNamespace(YOLO=Mock(return_value=model)),
                    "ultralytics.cfg": SimpleNamespace(DEFAULT_CFG_DICT={"quantize": None}),
                },
            ),
        ):
            loaded = YoloV8Engine()._load_model(config)
        self.assertIs(loaded, model)
        callback_name, callback = model.add_callback.call_args.args
        self.assertEqual(callback_name, "on_predict_start")
        callback(None)
        torch.set_num_threads.assert_called_with(3)
        cv2.setNumThreads.assert_called_once_with(1)
