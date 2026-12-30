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
TILED_DETECTION_INI = "ml-inspection-tiled.ini"
DetectionProfile = Literal["standard", "tiled"]
PAIRED_ILLUMINATIONS = (
    "h",
    "p",
)  # Catalog ILL #1 and #4, independent of camera serials.
_CLASS_FIELDS = {
    "class_order",
    "pass_classes",
    "fail_classes",
    "thresholds",
    "illumination_thresholds",
}


class MLConfig(BaseModel):
    python_executable: str = ""
    worker_timeout_seconds: int = Field(default=300, ge=5, le=1800)
    model_path: str = Field(min_length=1)
    device: str = "auto"
    cpu_threads: int = Field(default=2, ge=1, le=32)
    channels: list[Literal["h", "d", "n", "p"]] = Field(min_length=1, max_length=4)
    image_size: int = Field(default=1536, ge=32, le=4096)
    square_input: bool = False
    tile_height: int = Field(default=0, ge=0, le=4096)
    tile_width: int = Field(default=0, ge=0, le=4096)
    tile_merge_iou: float = Field(default=0.5, gt=0, le=1)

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
    paired_illuminations: bool = False
    illumination_thresholds: dict[Literal["h", "p"], dict[str, float]] = Field(
        default_factory=dict
    )
    debug_predictions: bool = False

    @property
    def tiled(self) -> bool:
        return self.tile_height > 0

    @model_validator(mode="after")
    def validate_classes(self):
        if self.tile_height or self.tile_width:
            if min(self.tile_height, self.tile_width) < 32 or self.square_input:
                raise ValueError(
                    "Tiled detection requires rectangular tiles of at least 32 pixels"
                )
        classes = set(self.class_order)
        if len(classes) != len(self.class_order) or len(set(self.channels)) != len(
            self.channels
        ):
            raise ValueError("ML class names and channels must be unique")
        codes = self.pass_classes + self.fail_classes
        if set(codes) != classes or len(codes) != len(classes):
            raise ValueError("Each ML class needs exactly one OK or NOK verdict")
        if set(self.thresholds) != classes or any(
            not 0 < value <= 1 for value in self.thresholds.values()
        ):
            raise ValueError(
                "Provide a threshold greater than 0 and at most 1 for every ML class"
            )
        if self.paired_illuminations and not set(PAIRED_ILLUMINATIONS).issubset(
            self.channels
        ):
            raise ValueError("Paired detection requires both ILL #1 (h) and #4 (p)")
        if (
            (self.paired_illuminations and not self.tiled)
            or self.illumination_thresholds
        ) and set(self.illumination_thresholds) != set(PAIRED_ILLUMINATIONS):
            raise ValueError(
                "Paired detection needs both illumination threshold columns"
            )
        for overrides in self.illumination_thresholds.values():
            if set(overrides) != classes or any(
                not 0 < value <= 0.5 for value in overrides.values()
            ):
                raise ValueError(
                    "Provide each illumination threshold above 0 and at most 0.5"
                )
        for channel in self.channels:
            if self.confidence > min(
                self.illumination_thresholds.get(channel, self.thresholds).values()
            ):
                raise ValueError("Global confidence cannot exceed a class threshold")
        return self

    def threshold_for(self, channel: str, code: str) -> float:
        return self.illumination_thresholds.get(channel, {}).get(
            code, self.thresholds[code]
        )

    def outcome_for(self, code: str) -> Literal["OK", "NOK"]:
        return "NOK" if code in self.fail_classes else "OK"

    def validate_required_pair(self, images) -> None:
        if self.paired_illuminations and any(
            channel not in images for channel in PAIRED_ILLUMINATIONS
        ):
            raise ValueError(
                "Incomplete detection pair: supply both ILL #1 (h) and #4 (p) from the same lens"
            )

    def weights_path(self) -> Path:
        path = Path(self.model_path).expanduser()
        return (path if path.is_absolute() else data_directory() / path).resolve()


def ml_configuration_path(
    *, seed: bool = True, profile: DetectionProfile = "standard"
) -> Path:
    if profile == "tiled":
        return (ensure_config_file if seed else config_file)(TILED_DETECTION_INI)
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
    thresholds: dict[str, str] = {}
    verdicts: dict[str, list[str]] = {"OK": [], "NOK": []}
    illumination_thresholds: dict[str, dict[str, str]] = {}
    for code, value in parser["classes"].items():
        fields = [field.strip() for field in value.split(",")]
        if len(fields) not in {2, 4} or fields[1].upper() not in verdicts:
            raise ValueError(
                f"Set {code} to threshold, verdict and optionally ILL #1 and #4 thresholds"
            )
        thresholds[code] = fields[0]
        verdicts[fields[1].upper()].append(code)
        for channel, threshold in zip(PAIRED_ILLUMINATIONS, fields[2:]):
            illumination_thresholds.setdefault(channel, {})[code] = threshold
    return MLConfig.model_validate(
        {
            **model_settings,
            "channels": channels,
            "class_order": list(thresholds),
            "thresholds": thresholds,
            "pass_classes": verdicts["OK"],
            "fail_classes": verdicts["NOK"],
            "illumination_thresholds": illumination_thresholds,
        }
    )


def detection_ini_text(config: MLConfig) -> str:
    parser = _ini_parser()
    settings = config.model_dump(exclude=_CLASS_FIELDS)
    settings["channels"] = ", ".join(config.channels)
    parser["model"] = {key: str(value) for key, value in settings.items()}
    parser["classes"] = {
        code: ", ".join(
            [
                str(config.thresholds[code]),
                config.outcome_for(code),
                *(
                    str(config.threshold_for(channel, code))
                    for channel in PAIRED_ILLUMINATIONS
                    if channel in config.illumination_thresholds
                ),
            ]
        )
        for code in config.class_order
    }
    output = StringIO()
    parser.write(output)
    return output.getvalue()


def validate_detection_profile(config: MLConfig, profile: DetectionProfile) -> MLConfig:
    if config.tiled != (profile == "tiled"):
        raise ValueError(
            f"The {profile} detection profile requires matching tile settings"
        )
    return config


def load_ml_config(profile: DetectionProfile = "standard") -> MLConfig:
    path = (
        ml_configuration_path(profile=profile)
        if profile == "tiled"
        else ml_configuration_path()
    )
    return validate_detection_profile(
        parse_ml_configuration(path, path.read_bytes()), profile
    )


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
