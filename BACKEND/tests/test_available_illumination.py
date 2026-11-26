"""Explicit available-camera ML mode is separate from four-camera rule checks."""

import io
import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.engines.available_channels import available_configuration
from app.engines.classification_config import ClassificationConfig
from app.engines.ml_config import MLConfig


def ml_config():
    return MLConfig.model_validate_json(
        (Path(__file__).parents[1] / "config/ml-inspection.json").read_text()
    )


class AvailableIlluminationTests(unittest.TestCase):
    def test_available_configuration_keeps_modality_and_does_not_change_defaults(self):
        original = ml_config()
        updated = available_configuration(original, {"n": "diffuse.png"})
        self.assertEqual(updated.channels, ["n"])
        self.assertEqual(original.channels, ["h", "d", "n", "p"])

    def test_classification_trained_on_h_rejects_n_and_empty_inputs(self):
        original = ClassificationConfig.model_validate_json(
            (
                Path(__file__).parents[1] / "config/classification-inspection.json"
            ).read_text()
        )
        for images in ({"n": "diffuse.png"}, {}, {"invalid": "x.png"}):
            with self.assertRaises(ValueError):
                available_configuration(original, images)
        self.assertEqual(
            available_configuration(original, {"h": "h.png"}).channels, ["h"]
        )

    def test_mixed_unconfigured_images_are_not_silently_dropped(self):
        config = ml_config().model_copy(update={"channels": ["n"]})
        with self.assertRaisesRegex(ValueError, "not enabled"):
            available_configuration(config, {"n": "n.png", "h": "h.png"})

    def test_single_camera_calls_only_explicit_ml_available_method(self):
        from app.engines.registry import engines
        from app.services.halcon_adapter import inspect_frame_paths

        engine = Mock()
        engine.inspect_available.return_value = {
            "status": "NOK",
            "defects": [{"name": "Surface", "confidence": 0.8, "channel": "n"}],
            "measurements": {},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "n.png"
            path.write_bytes(b"engine fixture")
            with patch.object(engines, "get", return_value=engine):
                result = inspect_frame_paths(
                    {"n": str(path)}, engine_name="yolov8", allow_partial=True
                )
        engine.inspect_lens.assert_not_called()
        engine.inspect_available.assert_called_once()
        self.assertEqual(set(engine.inspect_available.call_args.args[0]), {"n"})
        self.assertEqual(result["measurements"]["unavailable_channels"], "h,d,p")
        self.assertEqual(result["status"], "NOK")

    def test_normal_ml_mode_can_use_its_configured_single_modality(self):
        from app.engines.registry import engines
        from app.services.halcon_adapter import inspect_frame_paths

        engine = Mock()
        engine.inspect_lens.return_value = {
            "status": "WARN",
            "defects": [],
            "measurements": {},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "n.png"
            path.write_bytes(b"engine fixture")
            with patch.object(engines, "get", return_value=engine):
                result = inspect_frame_paths({"n": str(path)}, engine_name="yolov8")
        engine.inspect_available.assert_not_called()
        engine.inspect_lens.assert_called_once()
        self.assertEqual(result["status"], "WARN")

    def test_native_and_both_never_run_with_incomplete_inputs_even_opted_in(self):
        from app.engines.registry import engines
        from app.services.halcon_adapter import inspect_frame_paths

        with patch.object(engines, "get") as get:
            for name in ("halcon", "both"):
                with self.assertRaisesRegex(ValueError, "four illuminations"):
                    inspect_frame_paths(
                        {"n": "n.png"}, engine_name=name, allow_partial=True
                    )
        get.assert_not_called()

    def test_yolo_available_mode_filters_local_config_without_changing_saved_config(
        self,
    ):
        from app.engines.yolov8 import YoloV8Engine

        engine = YoloV8Engine()
        config = ml_config().model_copy(update={"python_executable": ""})
        with (
            patch("app.engines.yolov8.load_ml_config", return_value=config),
            patch.object(
                engine, "inspect_local", return_value={"status": "WARN"}
            ) as inspect,
        ):
            engine.inspect_available({"n": "n.png"})
        self.assertEqual(inspect.call_args.args[1].channels, ["n"])
        self.assertEqual(config.channels, ["h", "d", "n", "p"])

    def test_available_mode_is_explicit_in_external_worker_protocol(self):
        from app.engines.ml_process import MLWorker

        worker = MLWorker.__new__(MLWorker)
        worker._request_lock = threading.Lock()
        worker._closed = threading.Event()
        worker.process = SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
        worker.reader = SimpleNamespace(is_alive=lambda: True)
        worker.replies = queue.Queue()
        worker.replies.put({"result": {"status": "WARN", "defects": []}})
        worker.inspect_available({"n": "n.png"}, 1)
        self.assertEqual(
            json.loads(worker.process.stdin.getvalue()),
            {"images": {"n": "n.png"}, "available_only": True},
        )
