"""Shared selection for ML-only, combined inspection and readiness checks."""


def selected_ml_engine() -> str:
    from app.services import system_state

    return (
        "classification"
        if system_state.SYSTEM_SETTINGS.ml_model_type == "classification"
        else "yolov8"
    )


def active_detection_profile():
    from app.services import system_state

    return system_state.SYSTEM_SETTINGS.detection_profile


def validate_selected_ml(model_type: str | None = None, *, detection_profile=None):
    if model_type == "classification" or (
        model_type is None and selected_ml_engine() == "classification"
    ):
        from app.engines.classification_config import validate_classification_available

        return validate_classification_available()
    from app.engines.ml_config import load_ml_config, validate_ml_available

    profile = (
        detection_profile
        if detection_profile is not None
        else active_detection_profile()
    )
    if profile not in {"standard", "tiled"}:
        raise ValueError("Unknown detection profile")
    return (
        validate_ml_available(load_ml_config("tiled"))
        if profile == "tiled"
        else validate_ml_available()
    )
