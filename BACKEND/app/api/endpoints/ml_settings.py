"""Model settings use the same Setup + Service/Admin gate as machine settings."""

from fastapi import APIRouter, HTTPException

from app.api.dependencies import _require, _require_setup
from app.core.workers import WorkLane, run_worker
from app.engines.registry import engines
from app.services import system_state as state
from app.services.ml_settings import (
    ConfigurationConflict,
    ModelConfiguration,
    ModelType,
    read_configuration,
    save_configuration,
)

router = APIRouter()


@router.get("/config/ml-models/{model_type}", response_model=ModelConfiguration)
def model_configuration(model_type: ModelType):
    _require("Service")
    try:
        return read_configuration(model_type)
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error


def save_model_configuration(request: ModelConfiguration):
    _require_setup()
    _require("Service")
    from app.core.camera_operations import camera_inspection_active
    from app.services.jobs import JOBS, TASKS

    if (
        camera_inspection_active()
        or any(job.status in {"running", "queued"} for job in JOBS.values())
        or any(not task.done() for task in TASKS.values())
    ):
        raise HTTPException(
            409, "Finish or stop inspection before changing model configuration"
        )
    try:
        saved = save_configuration(request)
    except ConfigurationConflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except OSError as error:
        raise HTTPException(
            503, "Unable to save model configuration; check file permissions"
        ) from error
    engines.close()
    state.add_log(
        "info",
        f"{request.model_type.title()} model configuration saved by {state.current_session().username}",
    )
    return saved


@router.put("/config/ml-models/{model_type}", response_model=ModelConfiguration)
async def put_model_configuration(model_type: ModelType, request: ModelConfiguration):
    _require_setup()
    _require("Service")
    if model_type != request.model_type:
        raise HTTPException(422, "Model type in URL and request must match")
    # Drain a current single-frame request before replacing config or closing
    # its worker. Active batch jobs are rejected inside this serialized lane.
    return await run_worker(WorkLane.INFERENCE, save_model_configuration, request)
