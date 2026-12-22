"""Image classification only. Never fabricate detection boxes or read GT labels."""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Mapping

from app.engines.classification_config import (
    ClassificationConfig,
    load_classification_config,
)


class ClassificationEngine:
    version = "tensorflow-classification"

    def __init__(self):
        self._lock = threading.RLock()
        self._model = None
        self._key = None
        self._worker = None
        self._tested_worker = None
        self._device = "/CPU:0"

    @property
    def runtime_loaded(self) -> bool:
        worker = self._worker
        if worker is not None:
            return worker is self._tested_worker and worker.is_alive
        return self._model is not None

    def _load_model(self, config: ClassificationConfig):
        if not config.class_mapping_confirmed:
            raise ValueError(
                "Classification class mapping is unconfirmed; no inference was performed"
            )
        path = config.weights_path()
        if not path.is_file():
            raise ValueError(f"Classification weights not found: {path}")
        stat = path.stat()
        key = (
            path,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            stat.st_size,
            stat.st_ino,
            config.model_dump_json(),
        )
        if self._key == key:
            return self._model
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
        import tensorflow as tf

        try:
            tf.config.threading.set_intra_op_parallelism_threads(
                config.intra_op_threads
            )
            tf.config.threading.set_inter_op_parallelism_threads(1)
        except RuntimeError:
            pass  # The persistent runtime is already initialized.
        gpus = tf.config.list_physical_devices("GPU")
        if config.device == "0" and not gpus:
            raise ValueError("Classification GPU 0 is unavailable; choose CPU or Auto")
        self._device = "/GPU:0" if config.device != "cpu" and gpus else "/CPU:0"
        for gpu in gpus:
            try:
                tf.config.experimental.set_memory_growth(gpu, True)
            except RuntimeError:
                pass
        # Only administrator-selected, trusted local models are supported.
        with tf.device(self._device):
            if path.suffix.lower() == ".pb":
                graph_def = tf.compat.v1.GraphDef.FromString(path.read_bytes())
                wrapped = tf.compat.v1.wrap_function(
                    lambda: tf.import_graph_def(graph_def, name=""), []
                )
                try:
                    image = wrapped.graph.get_tensor_by_name("x:0")
                    probabilities = wrapped.graph.get_tensor_by_name("Identity:0")
                except KeyError as error:
                    raise ValueError(
                        "Frozen classification models require input x:0 and output Identity:0"
                    ) from error
                input_shape, output_shape = image.shape, probabilities.shape
                if image.dtype != tf.float32 or probabilities.dtype != tf.float32:
                    raise ValueError(
                        "Frozen classification input and output must be float32"
                    )
                predict = wrapped.prune(image, probabilities)
            else:
                model = tf.keras.models.load_model(str(path), compile=False)
                input_shape, output_shape = model.input_shape, model.output_shape

                def predict(pixels):
                    return model(pixels, training=False)

        expected = (None, config.image_height, config.image_width, 1)
        if tuple(input_shape) != expected or tuple(output_shape) != (
            None,
            len(config.classes),
        ):
            raise ValueError(
                f"Classification model shape mismatch: input {input_shape}, "
                f"output {output_shape}; expected {expected} and {len(config.classes)} classes"
            )
        self._model, self._key = predict, key
        return predict

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, False)

    def inspect_available(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, True)

    def _inspect(
        self, images: Mapping[str, str], available_only: bool
    ) -> dict[str, object]:
        config = load_classification_config()
        if available_only:
            from app.engines.available_channels import available_configuration

            config = available_configuration(config, images)
        if config.python_executable:
            from app.engines.ml_process import MLWorker

            with self._lock:
                if (
                    self._worker is None
                    or self._worker.executable != config.python_executable
                    or not self._worker.is_alive
                ):
                    self.close()
                    self._worker = MLWorker(config.python_executable, "classification")
                call = (
                    self._worker.inspect_available
                    if available_only
                    else self._worker.inspect
                )
                result = call(dict(images), config.worker_timeout_seconds)
                self._tested_worker = self._worker
                return result
        return self.inspect_local(images, config)

    def close(self):
        with self._lock:
            if self._worker is not None:
                self._worker.close()
                self._worker = None

    @staticmethod
    def select_prediction(scores, config: ClassificationConfig):
        try:
            values = [float(value) for value in scores]
        except (ValueError, TypeError) as error:
            raise ValueError(
                "Classification returned an invalid probability vector"
            ) from error
        if len(values) != len(config.classes) or not all(
            math.isfinite(value) for value in values
        ):
            raise ValueError("Classification returned an invalid probability vector")
        if any(value < 0 or value > 1 for value in values):
            raise ValueError("Classification returned probabilities outside 0–1")
        accepted = [
            i for i, item in enumerate(config.classes) if values[i] >= item.threshold
        ]
        index = (
            max(accepted, key=lambda i: values[i])
            if accepted
            else max(range(len(values)), key=lambda i: values[i])
        )
        return index, float(values[index]), bool(accepted)

    def inspect_local(
        self, images: Mapping[str, str], config: ClassificationConfig
    ) -> dict[str, object]:
        missing = [channel for channel in config.channels if channel not in images]
        if missing:
            raise ValueError(
                "Classification illumination missing: " + ", ".join(missing)
            )
        with self._lock:
            started = time.perf_counter()
            predict = self._load_model(config)
            prepare_ms = (time.perf_counter() - started) * 1000
            import numpy as np
            import tensorflow as tf
            from PIL import Image

            defects, statuses, measurements = [], [], {}
            inference_ms = 0.0
            for channel in config.channels:
                # Match supplied PIL L → area resize → fixed mean/std exactly.
                with Image.open(images[channel]) as original:
                    width, height = original.size
                    gray = np.asarray(original.convert("L"), dtype=np.float32)[
                        ..., None
                    ]
                with tf.device(self._device):
                    resized = tf.image.resize(
                        gray, [config.image_height, config.image_width], method="area"
                    )
                    normalized = (resized - config.image_mean) / (
                        config.image_std_dev + 1e-7
                    )
                    tick = time.perf_counter()
                    scores = np.asarray(predict(normalized[None, ...]))[0]
                    inference_ms += (time.perf_counter() - tick) * 1000
                index, confidence, above_threshold = self.select_prediction(
                    scores, config
                )
                category = config.classes[index]
                status = (
                    category.outcome
                    if above_threshold or config.low_confidence_policy == "class"
                    else "WARN"
                )
                statuses.append(status)
                defects.append(
                    {
                        "name": f"Classification:{category.label}",
                        "confidence": confidence,
                        "channel": channel,
                        "source_engine": "ml",
                        "class_outcome": category.outcome,
                        "tolerance": "IT" if status == "OK" else "AT",
                        "severity": "minor" if status == "OK" else "major",
                        "overlay_color": "#35d982"
                        if status == "OK"
                        else "#ffbd45"
                        if status == "WARN"
                        else "#ff5252",
                    }
                )
                measurements.update(
                    {
                        f"classification_{channel}_class": category.label,
                        f"classification_{channel}_confidence": round(confidence, 6),
                        f"classification_{channel}_above_threshold": int(
                            above_threshold
                        ),
                        "width_px": width,
                        "height_px": height,
                    }
                )
            return {
                "status": "NOK"
                if "NOK" in statuses
                else "WARN"
                if "WARN" in statuses
                else "OK",
                "defects": defects,
                "engine": self.version,
                "measurements": {
                    **measurements,
                    "classification_model": config.weights_path().name,
                    "classification_device": self._device,
                    "camera_count": len(config.channels),
                    "classification_images_inspected": len(config.channels),
                    "classification_inference_ms": round(inference_ms, 3),
                    "model_prepare_ms": round(prepare_ms, 3),
                },
            }
