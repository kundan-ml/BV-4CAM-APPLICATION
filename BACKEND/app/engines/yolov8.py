"""YOLO detection using workstation-configured weights and class verdicts.

One lens at a time, batch size one. No placeholder images, model downloads,
drawing, reports or image writes on the inference critical path.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections.abc import Mapping
from uuid import uuid4

from app.core.runtime_paths import data_directory
from app.engines.ml_config import PAIRED_ILLUMINATIONS, MLConfig, load_ml_config

logger = logging.getLogger(__name__)


class YoloV8Engine:
    version = "yolov8-detection"

    def __init__(self):
        self._lock = threading.RLock()
        self._model = None
        self._key = None
        self._device = "cpu"
        self._half = False
        self._precision_options: dict[str, int | bool] = {"half": False}
        self._worker = None
        self._worker_tiled = False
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
        self._model = None
        self._key = None
        os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
        os.environ["YOLO_OFFLINE"] = "true"
        os.environ["YOLO_AUTOINSTALL"] = "false"
        os.environ.setdefault("YOLO_CONFIG_DIR", str(data_directory() / "config"))
        try:
            import torch
            from ultralytics import YOLO
            from ultralytics.cfg import DEFAULT_CFG_DICT
        except ImportError as error:
            raise RuntimeError(
                "Install BACKEND/requirements-ml.txt before running ML inspection"
            ) from error
        device = "0" if torch.cuda.is_available() else "cpu"
        if config.device != "auto":
            device = config.device
        cuda = device.isdigit() or device.startswith("cuda")
        if cuda and not torch.cuda.is_available():
            raise ValueError("The configured detection GPU is unavailable")
        half = config.half and cuda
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
        if (
            set(names) != set(range(len(config.class_order)))
            or actual != config.class_order
        ):
            raise ValueError(
                f"ML model class order does not match the detection configuration: {actual}"
            )
        self._model, self._key, self._device, self._half = model, key, device, half
        self._precision_options = (
            {"quantize": 16 if half else 32}
            if "quantize" in DEFAULT_CFG_DICT
            else {"half": half}
        )
        return model

    def _get_worker(self, executable: str, *, tiled: bool = False):
        from app.engines.ml_process import MLWorker

        if (
            self._worker is None
            or self._worker.executable != executable
            or self._worker_tiled != tiled
            or not self._worker.is_alive
        ):
            self.close()
            self._worker = (
                MLWorker(executable, "detection-tiled")
                if tiled
                else MLWorker(executable)
            )
            self._worker_tiled = tiled
        return self._worker

    def prepare(self, config: MLConfig) -> None:
        with self._lock:
            if config.python_executable:
                worker = (
                    self._get_worker(config.python_executable, tiled=True)
                    if config.tiled
                    else self._get_worker(config.python_executable)
                )
                worker.prepare(config.worker_timeout_seconds)
                self._tested_worker = worker
            else:
                self.prepare_local(config)

    def prepare_local(self, config: MLConfig) -> None:
        with self._lock:
            self._load_model(config)

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, False)

    def inspect_available(self, images: Mapping[str, str]) -> dict[str, object]:
        return self._inspect(images, True)

    def _inspect(
        self, images: Mapping[str, str], available_only: bool
    ) -> dict[str, object]:
        from app.engines.selection import active_detection_profile

        config = (
            load_ml_config("tiled")
            if active_detection_profile() == "tiled"
            else load_ml_config()
        )
        if available_only:
            from app.engines.available_channels import available_configuration

            config = available_configuration(config, images)
        if config.python_executable:
            with self._lock:
                worker = (
                    self._get_worker(config.python_executable, tiled=True)
                    if config.tiled
                    else self._get_worker(config.python_executable)
                )
                call = worker.inspect_available if available_only else worker.inspect
                result = call(dict(images), config.worker_timeout_seconds)
                self._tested_worker = worker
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
        config.validate_required_pair(images)
        missing = [channel for channel in config.channels if channel not in images]
        if missing:
            raise ValueError("ML illumination missing: " + ", ".join(missing))
        if config.paired_illuminations and os.path.samefile(
            images[PAIRED_ILLUMINATIONS[0]], images[PAIRED_ILLUMINATIONS[1]]
        ):
            raise ValueError("The same source cannot fill both paired illuminations")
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
            trace_id = uuid4().hex if config.debug_predictions else ""
            trace = []

            def decode(channel):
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
                    raise ValueError(f"ML could not decode {channel} image")
                return image

            # Ultralytics NMS uses a strict > comparison in the tensor's
            # dtype. Leave one machine step below the requested floor there,
            # then enforce the exact inclusive threshold on returned scores.
            candidate_floor = config.confidence
            if config.paired_illuminations:
                candidate_floor -= math.ldexp(
                    candidate_floor, -10 if self._half else -23
                )

            def predict(source, expected):
                nonlocal inference_ms
                tick = time.perf_counter()
                results = model.predict(
                    source=source,
                    conf=candidate_floor,
                    iou=config.iou,
                    imgsz=(config.tile_height, config.tile_width)
                    if config.tiled
                    else config.image_size,
                    **({"batch": expected} if config.tiled else {}),
                    rect=not config.square_input,
                    device=self._device,
                    agnostic_nms=False,
                    max_det=config.max_detections,
                    augment=config.augment,
                    save=False,
                    save_txt=False,
                    verbose=False,
                    **self._precision_options,
                )
                if len(results) != expected:
                    raise ValueError(
                        "ML must return exactly one prediction per illumination"
                    )
                rows = [result.boxes.data.cpu().tolist() for result in results]
                inference_ms += (time.perf_counter() - tick) * 1000
                return rows

            paired_images = {}
            paired_rows = {}
            if config.paired_illuminations:
                paired_images = {
                    channel: decode(channel) for channel in PAIRED_ILLUMINATIONS
                }
                pair = list(paired_images.values())
                if (
                    not config.tiled
                    and config.square_input
                    and not config.augment
                    and pair[0].shape == pair[1].shape
                ):
                    paired_rows = dict(
                        zip(PAIRED_ILLUMINATIONS, predict(pair, 2), strict=True)
                    )
            for channel in config.channels:
                image = paired_images.pop(channel, None)
                if image is None:
                    image = decode(channel)
                image_height, image_width = image.shape[:2]
                if not width:
                    width, height = image_width, image_height
                if config.tiled:
                    from app.engines.tiled_detection import predict_tiles

                    rows = predict_tiles(image, config, predict)
                else:
                    rows = (
                        paired_rows.pop(channel)
                        if channel in paired_rows
                        else predict(image, 1)[0]
                    )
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
                    threshold = config.threshold_for(channel, code)
                    boundary = (
                        threshold
                        if config.illumination_thresholds
                        else float(np.float32(threshold))
                    )
                    if config.paired_illuminations:
                        floor = (
                            float(np.float32(config.confidence))
                            if config.tiled
                            else config.confidence
                        )
                        boundary = max(floor, boundary)
                    accepted_prediction = score >= boundary
                    if trace_id:
                        trace.append(
                            {
                                "illumination": channel,
                                "class": code,
                                "confidence": score,
                                "threshold": threshold,
                                "bbox_xyxy_px": [x1, y1, x2, y2],
                                "accepted": accepted_prediction,
                                "class_verdict": config.outcome_for(code),
                            }
                        )
                    if not accepted_prediction:
                        continue
                    x1, x2 = max(0, min(image_width, x1)), max(0, min(image_width, x2))
                    y1, y2 = (
                        max(0, min(image_height, y1)),
                        max(0, min(image_height, y2)),
                    )
                    if x2 <= x1 or y2 <= y1:
                        raise ValueError("ML returned an empty bounding box")
                    outcome = config.outcome_for(code)
                    fail = outcome == "NOK"
                    accepted.append(code)
                    defects.append(
                        {
                            "name": f"ML:{code}",
                            "confidence": float(score),
                            "applied_threshold": threshold,
                            "class_outcome": outcome,
                            "bbox_xywh_norm": [
                                x1 / image_width,
                                y1 / image_height,
                                (x2 - x1) / image_width,
                                (y2 - y1) / image_height,
                            ],
                            "channel": channel,
                            # Share the drawing across the pair without counting
                            # the other camera as a second detection.
                            **(
                                {"overlay_channels": list(PAIRED_ILLUMINATIONS)}
                                if config.paired_illuminations
                                and channel in PAIRED_ILLUMINATIONS
                                else {}
                            ),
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
            if config.paired_illuminations and any(
                channel not in empty for channel in PAIRED_ILLUMINATIONS
            ):
                for channel in PAIRED_ILLUMINATIONS:
                    if channel in empty:
                        channel_statuses[channel] = "OK"
            status = (
                "NOK"
                if "NOK" in channel_statuses.values()
                else "WARN"
                if "WARN" in channel_statuses.values()
                else "OK"
            )
            if trace_id:
                logger.info(
                    "ML inspection %s",
                    json.dumps(
                        {
                            "trace_id": trace_id,
                            "decision": status,
                            "predictions": trace,
                            "inference_ms": round(inference_ms, 3),
                            "total_ms": round(
                                (time.perf_counter() - started) * 1000, 3
                            ),
                            "channel_statuses": channel_statuses,
                        }
                    ),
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
                    "ml_detection_profile": "tiled" if config.tiled else "standard",
                    "ml_device": self._device,
                    "ml_precision": "fp16" if self._half else "fp32",
                    **(
                        {
                            "ml_pair_matching": "independent",
                            "ml_ill1_status": channel_statuses["h"],
                            "ml_ill4_status": channel_statuses["p"],
                        }
                        if config.paired_illuminations
                        else {}
                    ),
                    **({"ml_trace_id": trace_id} if trace_id else {}),
                    "ml_images_inspected": len(config.channels),
                    "ml_detections": len(defects),
                    "ml_no_detection_channels": ",".join(empty),
                    "ml_inference_ms": round(inference_ms, 3),
                    "ml_model_prepare_ms": round(model_load_ms, 3),
                },
            }
