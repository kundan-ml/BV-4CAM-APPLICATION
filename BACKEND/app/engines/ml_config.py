"""Portable, operator-owned detection model settings."""

from __future__ import annotations

import importlib.util
from configparser import ConfigParser
from configparser import Error as ConfigParserError
from io import StringIO
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.runtime_paths import config_file, data_directory, ensure_config_file

DETECTION_INI = "ml-inspection.ini"
_CLASS_FIELDS = {"class_order", "pass_classes", "fail_classes", "thresholds"}


class MLConfig(BaseModel):
    python_executable: str = ""
    worker_timeout_seconds: int = Field(default=300, ge=5, le=1800)
    model_path: str = Field(min_length=1)
    device: str = "auto"
    cpu_threads: int = Field(default=2, ge=1, le=32)
    channels: list[Literal["h", "d", "n", "p"]] = Field(min_length=1, max_length=4)
    image_size: int = Field(default=1536, ge=32, le=4096)
    square_input: bool = False
    confidence: float = Field(default=0.005, gt=0, le=1, allow_inf_nan=False)
    iou: float = Field(default=0.4, gt=0, le=1, allow_inf_nan=False)
    augment: bool = True
    half: bool = False
    max_detections: int = Field(default=1000, ge=1, le=10000)
    no_detection_status: Literal["OK", "WARN", "NOK"] = "OK"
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
            not 0 < value <= 1 for value in self.thresholds.values()
        ):
            raise ValueError(
                "Provide a threshold greater than 0 and at most 1 for every ML class"
            )
        if self.confidence > min(self.thresholds.values()):
            raise ValueError("Global confidence cannot exceed a class threshold")
        return self

    def weights_path(self) -> Path:
        path = Path(self.model_path).expanduser()
        return (path if path.is_absolute() else data_directory() / path).resolve()


def ml_configuration_path(*, seed: bool = True) -> Path:
    ini = config_file(DETECTION_INI)
    if ini.exists() or ini.is_symlink():
        return ini
    legacy_path = ensure_config_file if seed else config_file
    return legacy_path("ml-inspection.json")


def _ini_parser() -> ConfigParser:
    parser = ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str  # Class names must match the checkpoint's casing.
    return parser


def parse_ml_configuration(path: Path, data: bytes) -> MLConfig:
    if path.suffix != ".ini":
        return MLConfig.model_validate_json(data)
    parser = _ini_parser()
    try:
        parser.read_string(data.decode("utf-8-sig"), source=path.name)
    except ConfigParserError as error:
        raise ValueError(f"Invalid detection INI: {error}") from error
    if set(parser.sections()) != {"model", "classes"} or parser.defaults():
        raise ValueError("The detection INI requires [model] and [classes] sections")
    model_settings = parser["model"]
    if model_settings.keys() - (MLConfig.model_fields.keys() - _CLASS_FIELDS):
        raise ValueError("Unknown setting in the detection INI [model] section")
    channels = [
        channel.strip() for channel in model_settings.get("channels", "").split(",")
    ]
    thresholds, pass_classes, fail_classes = {}, [], []
    for code, value in parser["classes"].items():
        threshold, separator, outcome = value.partition(",")
        outcome = outcome.strip().upper()
        if not separator or outcome not in {"OK", "NOK"}:
            raise ValueError(f"Set {code} to a threshold followed by OK or NOK")
        thresholds[code] = threshold.strip()
        (pass_classes if outcome == "OK" else fail_classes).append(code)
    return MLConfig.model_validate(
        {
            **model_settings,
            "channels": channels,
            "class_order": list(thresholds),
            "thresholds": thresholds,
            "pass_classes": pass_classes,
            "fail_classes": fail_classes,
        }
    )


def detection_ini_text(config: MLConfig) -> str:
    parser = _ini_parser()
    settings = config.model_dump(exclude=_CLASS_FIELDS)
    settings["channels"] = ", ".join(config.channels)
    parser["model"] = {key: str(value) for key, value in settings.items()}
    parser["classes"] = {
        code: f"{config.thresholds[code]}, {'OK' if code in config.pass_classes else 'NOK'}"
        for code in config.class_order
    }
    output = StringIO()
    parser.write(output)
    return output.getvalue()


def load_ml_config() -> MLConfig:
    path = ml_configuration_path()
    return parse_ml_configuration(path, path.read_bytes())


def validate_ml_available(config: MLConfig | None = None) -> MLConfig:
    config = config if config is not None else load_ml_config()
    weights = config.weights_path()
    if weights.suffix.lower() != ".pt" or not weights.is_file():
        raise ValueError(
            f"ML model not found: {weights}. Install the trusted .pt file or update the detection model configuration."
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
