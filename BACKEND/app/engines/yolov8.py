"""YOLO detection using workstation-configured weights and class verdicts.

One lens at a time, batch size one. No placeholder images, model downloads,
drawing, reports or image writes on the inference critical path.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Mapping

from app.core.runtime_paths import data_directory
from app.engines.ml_config import MLConfig, load_ml_config


class YoloV8Engine:
    version = "yolov8-detection"

    def __init__(self):
        self._lock = threading.RLock()
        self._model = None
        self._key = None
        self._device = "cpu"
        self._worker = None
        self._tested_worker = None

    @property
    def runtime_loaded(self) -> bool:
        worker = self._worker
        if worker is not None:
            return worker is self._tested_worker and worker.is_alive
        return self._model is not None

    def _load_model(self, config: MLConfig):
        path = config.weights_path()
        if path.suffix.lower() != ".pt" or not path.is_file():
            raise ValueError(f"ML weights not found: {path}")
        info = path.stat()
        key = (
            path,
            info.st_mtime_ns,
            info.st_ctime_ns,
            info.st_size,
            info.st_ino,
            config.device,
            config.cpu_threads,
            config.half,
            tuple(config.class_order),
        )
        if key == self._key:
            return self._model
        os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
        os.environ["YOLO_OFFLINE"] = "true"
        os.environ["YOLO_AUTOINSTALL"] = "false"
        os.environ.setdefault("YOLO_CONFIG_DIR", str(data_directory() / "config"))
        try:
            import torch
            from ultralytics import YOLO
        except ImportError as error:
            raise RuntimeError(
                "Install BACKEND/requirements-ml.txt before running ML inspection"
            ) from error
        device = "0" if torch.cuda.is_available() else "cpu"
        if config.device != "auto":
            device = config.device
        if config.half and device == "cpu":
            raise ValueError(
                "Half precision requires an accelerator; use half=false on CPU"
            )
        # In the recommended setup this affects only the separate ML process.
        torch.set_num_threads(config.cpu_threads)
        import cv2

        cv2.setNumThreads(1)
        model = YOLO(str(path), task="detect")
        # Ultralytics' CPU device setup can override Torch's thread setting.
        # Its public prediction callback reapplies the cap after device setup.
        model.add_callback(
            "on_predict_start", lambda _: torch.set_num_threads(config.cpu_threads)
        )
        names = model.names
        actual = [names[index] for index in sorted(names)]
        if actual != config.class_order:
            raise ValueError(
                f"ML model class order does not match the detection configuration: {actual}"
            )
        self._model, self._key, self._device = model, key, device
        return model

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, False)

    def inspect_available(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, True)

    def _inspect(
        self, images: Mapping[str, str], available_only: bool
    ) -> dict[str, object]:
        config = load_ml_config()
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
                    self._worker = MLWorker(config.python_executable)
                call = (
                    self._worker.inspect_available
                    if available_only
                    else self._worker.inspect
                )
                result = call(dict(images), config.worker_timeout_seconds)
                self._tested_worker = self._worker
                return result
        with self._lock:
            if self._worker is not None:
                self.close()
            return self.inspect_local(images, config)

    def close(self):
        with self._lock:
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            self._tested_worker = None
            self._model = None
            self._key = None

    def inspect_local(
        self, images: Mapping[str, str], config: MLConfig
    ) -> dict[str, object]:
        missing = [channel for channel in config.channels if channel not in images]
        if missing:
            raise ValueError("ML illumination missing: " + ", ".join(missing))
        with self._lock:
            started = time.perf_counter()
            model = self._load_model(config)
            model_load_ms = (time.perf_counter() - started) * 1000
            try:
                import cv2
                import numpy as np
            except ImportError as error:
                raise RuntimeError(
                    "ML image dependencies are missing; install requirements-ml.txt"
                ) from error
            defects = []
            channel_statuses = {}
            empty = []
            inference_ms = 0.0
            width = height = 0
            for channel in config.channels:
                # IMREAD_COLOR matches the supplied script, including its
                # conversion of 16-bit TIFF pixels to 8-bit BGR.
                image = cv2.imread(images[channel], cv2.IMREAD_COLOR)
                if image is None:
                    try:
                        image = cv2.imdecode(
                            np.fromfile(images[channel], dtype=np.uint8),
                            cv2.IMREAD_COLOR,
                        )
                    except (OSError, ValueError) as error:
                        raise ValueError(
                            f"ML could not read {channel} image"
                        ) from error
                if image is None:
                    raise ValueError(
                        f"ML could not decode {channel} image; no placeholder inference was performed"
                    )
                image_height, image_width = image.shape[:2]
                if not width:
                    width, height = image_width, image_height
                tick = time.perf_counter()
                results = model.predict(
                    source=image,
                    conf=config.confidence,
                    iou=config.iou,
                    imgsz=config.image_size,
                    rect=not config.square_input,
                    device=self._device,
                    agnostic_nms=False,
                    half=config.half,
                    max_det=config.max_detections,
                    augment=config.augment,
                    save=False,
                    save_txt=False,
                    verbose=False,
                )
                if len(results) != 1:
                    raise ValueError(
                        "ML must return exactly one prediction per illumination"
                    )
                rows = results[0].boxes.data.cpu().tolist()
                inference_ms += (time.perf_counter() - tick) * 1000
                accepted = []
                for row in rows:
                    if len(row) != 6 or not all(math.isfinite(value) for value in row):
                        raise ValueError("ML returned invalid detection geometry")
                    x1, y1, x2, y2, score, class_id = row
                    index = int(class_id)
                    if (
                        index != class_id
                        or not 0 <= index < len(config.class_order)
                        or not 0 <= score <= 1
                    ):
                        raise ValueError("ML returned an invalid class/confidence")
                    code = config.class_order[index]
                    if score < float(np.float32(config.thresholds[code])):
                        continue
                    x1, x2 = max(0, min(image_width, x1)), max(0, min(image_width, x2))
                    y1, y2 = (
                        max(0, min(image_height, y1)),
                        max(0, min(image_height, y2)),
                    )
                    if x2 <= x1 or y2 <= y1:
                        raise ValueError("ML returned an empty bounding box")
                    fail = code in config.fail_classes
                    accepted.append(code)
                    defects.append(
                        {
                            "name": f"ML:{code}",
                            "confidence": float(score),
                            "bbox_xywh_norm": [
                                x1 / image_width,
                                y1 / image_height,
                                (x2 - x1) / image_width,
                                (y2 - y1) / image_height,
                            ],
                            "channel": channel,
                            "source_engine": "ml",
                            "severity": "major" if fail else "minor",
                            "tolerance": "AT" if fail else "IT",
                            "overlay_color": "#ff5252" if fail else "#35d982",
                        }
                    )
                channel_statuses[channel] = (
                    "NOK"
                    if any(code in config.fail_classes for code in accepted)
                    else "OK"
                    if accepted
                    else config.no_detection_status
                )
                if not accepted:
                    empty.append(channel)
            status = (
                "NOK"
                if "NOK" in channel_statuses.values()
                else "WARN"
                if "WARN" in channel_statuses.values()
                else "OK"
            )
            return {
                "status": status,
                "defects": defects,
                "engine": self.version,
                "channel_statuses": channel_statuses,
                "measurements": {
                    "width_px": width,
                    "height_px": height,
                    "camera_count": len(images),
                    "ml_model": config.weights_path().name,
                    "ml_device": self._device,
                    "ml_images_inspected": len(config.channels),
                    "ml_detections": len(defects),
                    "ml_no_detection_channels": ",".join(empty),
                    "ml_inference_ms": round(inference_ms, 3),
                    "ml_model_prepare_ms": round(model_load_ms, 3),
                },
            }
