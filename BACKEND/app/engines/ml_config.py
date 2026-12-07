"""Portable, operator-owned configuration for the supplied Epoch-26 detector."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.runtime_paths import data_directory, ensure_config_file


class MLConfig(BaseModel):
    python_executable: str = ""
    worker_timeout_seconds: int = Field(default=300, ge=5, le=1800)
    model_path: str = Field(min_length=1)
    device: str = "auto"
    cpu_threads: int = Field(default=2, ge=1, le=32)
    channels: list[Literal["h", "d", "n", "p"]] = Field(min_length=1, max_length=4)
    image_size: int = Field(default=1536, ge=32, le=4096)
    confidence: float = Field(default=0.005, gt=0, le=1, allow_inf_nan=False)
    iou: float = Field(default=0.4, gt=0, le=1, allow_inf_nan=False)
    augment: bool = True
    half: bool = False
    max_detections: int = Field(default=1000, ge=1, le=10000)
    no_detection_status: Literal["WARN", "NOK"] = "WARN"
    class_order: list[str] = Field(min_length=1)
    pass_classes: list[str]
    fail_classes: list[str]
    thresholds: dict[str, float]

    @model_validator(mode="after")
    def validate_classes(self):
        classes = set(self.class_order)
        if len(classes) != len(self.class_order) or len(set(self.channels)) != len(
            self.channels
        ):
            raise ValueError("ML class names and channels must be unique")
        if (
            set(self.pass_classes) & set(self.fail_classes)
            or set(self.pass_classes) | set(self.fail_classes) != classes
        ):
            raise ValueError(
                "Every ML class must belong to exactly one PASS/FAIL category"
            )
        if set(self.thresholds) != classes or any(
            not 0.02 <= value <= 1 for value in self.thresholds.values()
        ):
            raise ValueError("Provide a threshold from 0.02 to 1 for every ML class")
        if self.confidence > min(self.thresholds.values()):
            raise ValueError("Global confidence cannot exceed a class threshold")
        return self

    def weights_path(self) -> Path:
        path = Path(self.model_path).expanduser()
        return (path if path.is_absolute() else data_directory() / path).resolve()


def load_ml_config() -> MLConfig:
    path = ensure_config_file("ml-inspection.json")
    return MLConfig.model_validate_json(path.read_text(encoding="utf-8"))


def validate_ml_available(config: MLConfig | None = None) -> MLConfig:
    config = config if config is not None else load_ml_config()
    weights = config.weights_path()
    if weights.suffix.lower() != ".pt" or not weights.is_file():
        raise ValueError(
            f"ML model not found: {weights}. Place your trusted epoch26.pt file there or update config/ml-inspection.json."
        )
    if config.python_executable:
        if not Path(config.python_executable).expanduser().is_file():
            raise ValueError("The configured ML Python executable does not exist")
    elif any(
        importlib.util.find_spec(name) is None
        for name in ("ultralytics", "torch", "cv2")
    ):
        raise ValueError(
            "ML runtime is not installed. Install BACKEND/requirements-ml.txt in the backend Python environment."
        )
    return config
