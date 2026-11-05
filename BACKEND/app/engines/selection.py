"""Shared selection for ML-only, combined inspection and readiness checks."""


def selected_ml_engine() -> str:
    from app.services import system_state

    return (
        "classification"
        if system_state.SYSTEM_SETTINGS.ml_model_type == "classification"
        else "yolov8"
    )


def validate_selected_ml(model_type: str | None = None):
    if model_type == "classification" or (
        model_type is None and selected_ml_engine() == "classification"
    ):
        from app.engines.classification_config import validate_classification_available

        return validate_classification_available()
    from app.engines.ml_config import validate_ml_available

    return validate_ml_available()
