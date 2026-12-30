"""Validated, atomic model configuration; never run client-submitted Python."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.core.runtime_paths import ensure_config_file
from app.engines.classification_config import (
    CLASSIFICATION_WEIGHT_SUFFIXES,
    ClassificationConfig,
)
from app.engines.ml_config import (
    DetectionProfile,
    MLConfig,
    detection_ini_text,
    ml_configuration_path,
    parse_ml_configuration,
    validate_detection_profile,
)

ModelType = Literal["detection", "detection-tiled", "classification"]


def runtime_model_type(stage: str, detection_profile: DetectionProfile) -> str:
    return (
        "detection-tiled"
        if stage == "detection" and detection_profile == "tiled"
        else stage
    )


class ModelConfiguration(BaseModel):
    model_type: ModelType
    revision: str
    config: MLConfig | ClassificationConfig


class ConfigurationConflict(ValueError):
    pass


def configuration_path(model_type: ModelType) -> Path:
    if model_type == "detection-tiled":
        return ml_configuration_path(profile="tiled")
    if model_type == "detection":
        return ml_configuration_path()
    return ensure_config_file("classification-inspection.json")


def read_configuration(model_type: ModelType) -> ModelConfiguration:
    path = configuration_path(model_type)
    data = path.read_bytes()
    config = (
        validate_detection_profile(
            parse_ml_configuration(path, data),
            "tiled" if model_type == "detection-tiled" else "standard",
        )
        if model_type != "classification"
        else ClassificationConfig.model_validate_json(data)
    )
    return ModelConfiguration(
        model_type=model_type,
        revision=hashlib.sha256(data).hexdigest(),
        config=config,
    )


def validate_configuration(
    request: ModelConfiguration, previous: ModelConfiguration
) -> None:
    expected = (
        ClassificationConfig if request.model_type == "classification" else MLConfig
    )
    if not isinstance(request.config, expected):
        raise ValueError("Configuration does not match the selected model type")
    config = request.config
    suffixes = (
        {".pt"} if isinstance(config, MLConfig) else CLASSIFICATION_WEIGHT_SUFFIXES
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
    # the configuration file deliberately for a different trained class mapping.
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
    if isinstance(config, MLConfig):
        validate_detection_profile(
            config, "tiled" if request.model_type == "detection-tiled" else "standard"
        )
    if isinstance(config, MLConfig) and old_classes != new_classes:
        raise ValueError(
            "Class order/names must match the trained model; only thresholds and outcomes can be edited here"
        )


def save_configuration(request: ModelConfiguration) -> ModelConfiguration:
    path = configuration_path(request.model_type)
    previous = read_configuration(request.model_type)
    if previous.revision != request.revision:
        raise ConfigurationConflict(
            "Model configuration changed in another session. Reload before saving."
        )
    validate_configuration(request, previous)
    config = request.config
    contents = (
        detection_ini_text(config)
        if isinstance(config, MLConfig) and path.suffix == ".ini"
        else config.model_dump_json(indent=2) + "\n"
    )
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
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return read_configuration(request.model_type)
