"""Prepare complete recipes off the inference lane, then commit validated changes."""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path

from app.engines.classification_config import (
    ClassificationConfig,
    validate_classification_available,
)
from app.engines.ml_config import (
    MLConfig,
    validate_detection_profile,
    validate_ml_available,
)
from app.models.hardware import CameraParameters
from app.models.inspection_recipe import (
    RecipeCamera,
    RecipeConfiguration,
    RecipeInput,
    RecipeModel,
)
from app.persistence.files import replace_bytes
from app.services import ml_settings

_LOCAL_FIELDS = {"model_path", "python_executable", "device"}
_SCHEMAS = {"detection": MLConfig, "classification": ClassificationConfig}


def file_identity(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


@lru_cache(maxsize=24)
def _weight_digest(path: Path, identity: tuple[int, int, int, int]) -> str:
    with path.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    if file_identity(path) != identity:
        raise ValueError("Model weights changed while being checked. Try again.")
    return checksum


def portable_configuration(config: MLConfig | ClassificationConfig) -> dict:
    return config.model_dump(mode="json", exclude=_LOCAL_FIELDS)


def validate_portable(recipe: RecipeInput) -> None:
    if recipe.configuration is None:
        return
    for name, item in recipe.configuration.models.items():
        schema = _SCHEMAS[name]
        allowed = set(schema.model_fields) - _LOCAL_FIELDS
        required = (
            allowed - {"square_input", "tile_height", "tile_width", "tile_merge_iou"}
            if name == "detection"
            else allowed
        )
        if not required <= item.configuration.keys() <= allowed:
            raise ValueError(f"{name}: recipe must include its portable settings only")
        config = schema.model_validate({**item.configuration, "model_path": "local"})
        if isinstance(config, MLConfig):
            validate_detection_profile(config, recipe.pipeline.detection_profile)


def snapshot(recipe: RecipeInput, inventory: dict) -> RecipeInput:
    models = {}
    for name in recipe.pipeline.inspection_pipeline:
        if name == "rule-based":
            continue
        profile = ml_settings.runtime_model_type(
            name, recipe.pipeline.detection_profile
        )
        config = ml_settings.read_configuration(profile).config
        path = config.weights_path()
        models[name] = RecipeModel(
            weights_sha256=_weight_digest(path, file_identity(path)),
            configuration=portable_configuration(config),
        )
    cameras = []
    for assignment in inventory["config"]["cameras"]:
        if not assignment["enabled"]:
            continue
        current = inventory["connected"].get(assignment["id"], {})
        if not current.get("connected"):
            continue
        values = {
            key: bool(node["value"]) if key == "reverse_x" else node["value"]
            for key, node in current.get("parameters", {}).items()
            if key in CameraParameters.model_fields and node and node.get("writable")
        }
        if values:
            cameras.append(
                RecipeCamera(
                    head=assignment["head"],
                    channel=assignment["channel"],
                    parameters=CameraParameters.model_validate(values),
                )
            )
    return RecipeInput.model_validate(
        {
            **recipe.model_dump(),
            "configuration": RecipeConfiguration(models=models, cameras=cameras),
        }
    )


@dataclass(frozen=True)
class PreparedModel:
    current: ml_settings.ModelConfiguration
    target: ml_settings.ModelConfiguration
    weight_file: Path
    identity: tuple[int, int, int, int]


def prepare(recipe: RecipeInput) -> dict[str, PreparedModel]:
    validate_portable(recipe)
    result = {}
    if recipe.configuration is None:
        return result
    for name, entry in recipe.configuration.models.items():
        profile = ml_settings.runtime_model_type(
            name, recipe.pipeline.detection_profile
        )
        current = ml_settings.read_configuration(profile)
        local = current.config.model_dump(include=_LOCAL_FIELDS)
        updated = _SCHEMAS[name].model_validate({**entry.configuration, **local})
        path = updated.weights_path()
        if not path.is_file():
            raise ValueError(
                f"{name}: configure the matching local model file before activation"
            )
        identity = file_identity(path)
        if _weight_digest(path, identity) != entry.weights_sha256:
            raise ValueError(
                f"{name}: local model weights do not match the recipe checksum"
            )
        target = current.model_copy(update={"config": updated})
        ml_settings.validate_configuration(target, current)
        if isinstance(updated, MLConfig):
            validate_ml_available(updated)
        else:
            validate_classification_available(updated)
        result[name] = PreparedModel(current, target, path, identity)
    return result


def commit_models(
    prepared: dict[str, PreparedModel], rollback_dir: Path
) -> dict[Path, bytes]:
    previous = {}
    for name, item in prepared.items():
        path = ml_settings.configuration_path(item.current.model_type)
        if (
            ml_settings.read_configuration(item.current.model_type).revision
            != item.current.revision
            or file_identity(item.weight_file) != item.identity
        ):
            raise ValueError(
                f"{name}: local model or configuration changed. Preview the recipe again."
            )
        previous[path] = path.read_bytes()
    for path, data in previous.items():
        replace_bytes(rollback_dir / path.name, data)
    try:
        for name, item in prepared.items():
            ml_settings.save_configuration(item.target)
    except Exception:
        restore_models(previous)
        raise
    return previous


def restore_models(previous: dict[Path, bytes]) -> None:
    errors = []
    for path, data in previous.items():
        try:
            replace_bytes(path, data)
        except OSError as error:
            errors.append(error)
    if errors:
        raise OSError(
            "Model rollback was incomplete. Previous configuration is in the recipe rollback folder."
        ) from ExceptionGroup("Recipe rollback", errors)
