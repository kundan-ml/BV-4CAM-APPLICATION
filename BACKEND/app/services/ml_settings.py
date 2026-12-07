"""Validated, atomic model configuration; never run client-submitted Python."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.core.runtime_paths import ensure_config_file
from app.engines.classification_config import ClassificationConfig
from app.engines.ml_config import MLConfig

ModelType = Literal["detection", "classification"]


class ModelConfiguration(BaseModel):
    model_type: ModelType
    revision: str
    config: MLConfig | ClassificationConfig


class ConfigurationConflict(ValueError):
    pass


def configuration_path(model_type: ModelType) -> Path:
    return ensure_config_file(
        "ml-inspection.json"
        if model_type == "detection"
        else "classification-inspection.json"
    )


def read_configuration(model_type: ModelType) -> ModelConfiguration:
    data = configuration_path(model_type).read_bytes()
    model = MLConfig if model_type == "detection" else ClassificationConfig
    return ModelConfiguration(
        model_type=model_type,
        revision=hashlib.sha256(data).hexdigest(),
        config=model.model_validate_json(data),
    )


def validate_configuration(request: ModelConfiguration, previous: ModelConfiguration) -> None:
    expected = MLConfig if request.model_type == "detection" else ClassificationConfig
    if not isinstance(request.config, expected):
        raise ValueError("Configuration does not match the selected model type")
    config = request.config
    suffixes = (
        {".pt"} if request.model_type == "detection" else {".h5", ".hdf5", ".keras"}
    )
    if (
        config.weights_path().suffix.lower() not in suffixes
        or not config.weights_path().is_file()
    ):
        raise ValueError(
            "The model file must exist on the backend computer and match the model format"
        )
    if (
        config.python_executable
        and not Path(config.python_executable).expanduser().is_file()
    ):
        raise ValueError("Python executable not found on the backend computer")
    # Class order is a trained-model contract, not a cosmetic setting. Replace
    # the documented JSON deliberately for a different trained class mapping.
    previous = previous.config
    old_classes = (
        previous.class_order
        if isinstance(previous, MLConfig)
        else [(c.code, c.label) for c in previous.classes]
    )
    new_classes = (
        config.class_order
        if isinstance(config, MLConfig)
        else [(c.code, c.label) for c in config.classes]
    )
    if request.model_type == "detection" and old_classes != new_classes:
        raise ValueError(
            "Class order/names must match the trained model; only thresholds and outcomes can be edited here"
        )


def save_configuration(request: ModelConfiguration) -> ModelConfiguration:
    path = configuration_path(request.model_type)
    previous = read_configuration(request.model_type)
    if previous.revision != request.revision:
        raise ConfigurationConflict("Model configuration changed in another session. Reload before saving.")
    validate_configuration(request, previous)
    config = request.config
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=path.name,
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(config.model_dump_json(indent=2) + "\n")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return read_configuration(request.model_type)
