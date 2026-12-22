"""Portable preprocessing/class-index contract for the supplied TF classifier."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.runtime_paths import data_directory, ensure_config_file

CLASSIFICATION_WEIGHT_SUFFIXES = frozenset({".h5", ".hdf5", ".keras", ".pb"})


class ClassificationClass(BaseModel):
    code: str = Field(min_length=1, max_length=3, pattern=r"^[A-Z0-9]+$")
    label: str = Field(min_length=1, max_length=100)
    threshold: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    outcome: Literal["OK", "NOK"] = "NOK"


class ClassificationConfig(BaseModel):
    python_executable: str = ""
    worker_timeout_seconds: int = Field(default=300, ge=5, le=1800)
    model_path: str = Field(min_length=1)
    device: Literal["cpu", "auto", "0"] = "cpu"
    channels: list[Literal["h", "d", "n", "p"]] = Field(
        default_factory=lambda: ["h"], min_length=1, max_length=4
    )
    image_height: int = Field(default=576, ge=32, le=4096)
    image_width: int = Field(default=672, ge=32, le=4096)
    image_mean: float = Field(default=79.09531123108258, allow_inf_nan=False)
    image_std_dev: float = Field(default=92.2893560979723, gt=0, allow_inf_nan=False)
    intra_op_threads: int = Field(default=2, ge=1, le=32)
    low_confidence_policy: Literal["class", "WARN"] = "class"
    expected_output_classes: int = Field(default=10, ge=1, le=100)
    class_mapping_confirmed: bool = False
    classes: list[ClassificationClass] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_unique(self):
        if len(set(self.channels)) != len(self.channels):
            raise ValueError("Classification channels must be unique")
        for field in ("code", "label"):
            values = [getattr(item, field) for item in self.classes]
            if len(set(values)) != len(values):
                raise ValueError(f"Classification {field}s must be unique")
        if (
            self.class_mapping_confirmed
            and len(self.classes) != self.expected_output_classes
        ):
            raise ValueError(
                "Confirmed class mapping must contain exactly the model's output class count"
            )
        return self

    def weights_path(self) -> Path:
        path = Path(self.model_path).expanduser()
        return (path if path.is_absolute() else data_directory() / path).resolve()


def load_classification_config() -> ClassificationConfig:
    path = ensure_config_file("classification-inspection.json")
    return ClassificationConfig.model_validate_json(path.read_text(encoding="utf-8"))


def validate_classification_available(
    config: ClassificationConfig | None = None,
) -> ClassificationConfig:
    config = config if config is not None else load_classification_config()
    if not config.class_mapping_confirmed:
        raise ValueError(
            "Classification mapping is not confirmed. Provide the trained class order in Settings → Configure model before enabling classification."
        )
    path = config.weights_path()
    if path.suffix.lower() not in CLASSIFICATION_WEIGHT_SUFFIXES or not path.is_file():
        raise ValueError(
            f"Classification model file is missing or has an unsupported format: {path}"
        )
    if config.python_executable:
        if not Path(config.python_executable).expanduser().is_file():
            raise ValueError("The classification Python executable does not exist")
    elif any(importlib.util.find_spec(name) is None for name in ("tensorflow", "PIL")):
        raise ValueError(
            "Classification runtime missing. Select a Python environment with "
            "BACKEND/requirements-classification.txt installed."
        )
    return config
