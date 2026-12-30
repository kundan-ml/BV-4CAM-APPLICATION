"""Named pipeline recipes; activation reuses the existing settings safety gates."""

import asyncio
import json
from collections.abc import Callable
from typing import TypeVar
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from app.api.dependencies import _require, _require_setup
from app.core.camera_operations import camera_inspection
from app.core.config import settings
from app.core.workers import WorkLane, run_worker
from app.models.inspection_recipe import (
    InspectionRecipe,
    RecipeDeletion,
    RecipeExport,
    RecipeInput,
    RecipeList,
)
from app.models.system import SystemSettings
from app.services import inspection_recipes as recipes
from app.services import recipe_configuration as complete
from app.services import system_state as state

router = APIRouter(prefix="/config/inspection-recipes")
T = TypeVar("T")


def _read_or_fail(callback: Callable[[], T]) -> T:
    try:
        return callback()
    except recipes.RecipeConflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except OSError as error:
        raise HTTPException(
            503, "Recipe storage is unavailable; existing data was preserved"
        ) from error


@router.get("", response_model=RecipeList, response_model_exclude_none=True)
def list_inspection_recipes():
    _require("Service")
    return RecipeList(
        recipes=_read_or_fail(lambda: recipes.list_recipes(settings.storage_path)),
        maximum=recipes.MAXIMUM_RECIPES,
    )


@router.post(
    "",
    response_model=InspectionRecipe,
    response_model_exclude_none=True,
    status_code=201,
)
def create_inspection_recipe(request: RecipeInput):
    _require_setup()
    _require("Administrator")
    _read_or_fail(lambda: complete.validate_portable(request))
    recipe = _read_or_fail(
        lambda: recipes.create_recipe(
            settings.storage_path, request, state.current_session().username
        )
    )
    state.add_log(
        "info",
        f"Inspection pipeline recipe {recipe.id} created by {state.current_session().username}",
    )
    return recipe


@router.post(
    "/import",
    response_model=InspectionRecipe,
    response_model_exclude_none=True,
    status_code=201,
)
def import_inspection_recipe(request: RecipeExport):
    return create_inspection_recipe(request.recipe)


@router.get("/{identifier}/export", response_model=RecipeExport)
def export_inspection_recipe(identifier: str):
    _require("Service")
    payload = _read_or_fail(
        lambda: recipes.export_recipe(settings.storage_path, identifier)
    )
    return JSONResponse(
        payload.model_dump(mode="json", exclude_none=True),
        headers={
            "Content-Disposition": f'attachment; filename="inspection-recipe-{identifier}.json"'
        },
    )


@router.delete("/{identifier}", response_model=RecipeDeletion)
def delete_inspection_recipe(identifier: str):
    _require_setup()
    _require("Administrator")
    _read_or_fail(lambda: recipes.delete_recipe(settings.storage_path, identifier))
    state.add_log(
        "info",
        f"Inspection pipeline recipe {identifier} deleted by {state.current_session().username}",
    )
    return RecipeDeletion(deleted=identifier)


def _activate_recipe(identifier: str) -> SystemSettings:
    from app.api.endpoints.system import put_settings
    from app.core.camera_operations import camera_inspection_active
    from app.services.jobs import JOBS, TASKS

    _require_setup()
    _require("Administrator")
    if (
        camera_inspection_active()
        or any(job.status in {"running", "queued"} for job in JOBS.values())
        or any(not task.done() for task in TASKS.values())
    ):
        raise HTTPException(409, "Finish or stop inspection before activating a recipe")
    recipe = _read_or_fail(
        lambda: recipes.get_recipe(settings.storage_path, identifier)
    )
    # Revalidate the merged complete model; model_copy(update=...) skips validators.
    request = SystemSettings.model_validate(
        {**state.SYSTEM_SETTINGS.model_dump(), **recipe.pipeline.model_dump()}
    )
    result = put_settings(request)
    state.add_log(
        "info",
        f"Inspection pipeline recipe {recipe.id} activated by {state.current_session().username}",
    )
    return result


@router.post(
    "/snapshot",
    response_model=InspectionRecipe,
    response_model_exclude_none=True,
    status_code=201,
)
async def snapshot_inspection_recipe(request: RecipeInput):
    from app.api.endpoints.hardware import call_camera, require_idle
    from app.services.workstation_diagnostics import selected_pipeline

    _require_setup()
    _require("Administrator")
    require_idle()
    current = state.SYSTEM_SETTINGS
    if (
        selected_pipeline() != request.pipeline.inspection_pipeline
        or current.pipeline_execution != request.pipeline.pipeline_execution
        or (
            "detection" in request.pipeline.inspection_pipeline
            and current.detection_profile != request.pipeline.detection_profile
        )
    ):
        raise HTTPException(
            409, "Apply the requested inspection sequence before saving the recipe"
        )
    inventory = await call_camera("snapshot")
    recipe = await run_worker(
        WorkLane.MAINTENANCE,
        _read_or_fail,
        lambda: complete.snapshot(request, inventory),
    )
    return create_inspection_recipe(recipe)


async def _prepared_recipe(identifier: str):
    recipe = _read_or_fail(
        lambda: recipes.get_recipe(settings.storage_path, identifier)
    )
    prepared = await run_worker(
        WorkLane.MAINTENANCE, _read_or_fail, lambda: complete.prepare(recipe)
    )
    return recipe, prepared


@router.get("/{identifier}/preview")
async def preview_inspection_recipe(identifier: str):
    from app.api.endpoints.hardware import call_camera, require_idle
    from app.services.workstation_diagnostics import selected_pipeline

    _require("Service")
    recipe, prepared = await _prepared_recipe(identifier)
    cameras = recipe.configuration.cameras if recipe.configuration else []
    if cameras:
        require_idle()
    plan = await call_camera("recipe_camera_plan", cameras) if cameras else []
    model_changes = {}
    for name, item in prepared.items():
        before = complete.portable_configuration(item.current.config)
        after = complete.portable_configuration(item.target.config)
        model_changes[name] = {
            key: {"previous": before[key], "next": value}
            for key, value in after.items()
            if before[key] != value
        }
    return {
        "current_order": selected_pipeline(),
        "current_policy": state.SYSTEM_SETTINGS.pipeline_execution,
        "recipe_order": recipe.pipeline.inspection_pipeline,
        "recipe_policy": recipe.pipeline.pipeline_execution,
        "models": model_changes,
        "cameras": [
            {
                "camera": camera,
                "previous": previous.model_dump(exclude_none=True),
                "next": changes.model_dump(exclude_none=True),
            }
            for camera, previous, changes in plan
        ],
    }


def _commit_complete(recipe, prepared, rollback):
    from app.engines.registry import engines
    from app.persistence.files import replace_bytes
    from app.services.settings_service import persist_settings

    request = SystemSettings.model_validate(
        {**state.SYSTEM_SETTINGS.model_dump(), **recipe.pipeline.model_dump()}
    )
    engines.close()
    replace_bytes(
        rollback / "system_settings.json",
        state.SYSTEM_SETTINGS.model_dump_json(indent=2).encode(),
    )
    previous = complete.commit_models(prepared, rollback)
    try:
        persist_settings(settings.storage_path, request, state.current_session())
    except Exception:
        complete.restore_models(previous)
        raise
    state.SYSTEM_SETTINGS = request
    return request


@router.post("/{identifier}/activate", response_model=SystemSettings)
async def activate_inspection_recipe(identifier: str):
    _require_setup()
    _require("Administrator")
    recipe = _read_or_fail(
        lambda: recipes.get_recipe(settings.storage_path, identifier)
    )
    if recipe.configuration is None:
        return await run_worker(WorkLane.INFERENCE, _activate_recipe, identifier)

    recipe, prepared = await _prepared_recipe(identifier)
    operation = asyncio.create_task(_activate_complete(recipe, prepared))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        await asyncio.shield(operation)
        raise


async def _activate_complete(recipe, prepared):
    from app.api.endpoints.hardware import call_camera, require_idle
    from app.persistence.files import replace_bytes

    _require_setup()
    require_idle()
    with camera_inspection():
        # With admission closed, drain a single-frame request already in the lane
        # before changing camera settings or writing any configuration.
        await run_worker(WorkLane.INFERENCE, lambda: None)
        plan = await call_camera("recipe_camera_plan", recipe.configuration.cameras)
        backup = settings.storage_path / "recipe-rollbacks" / uuid4().hex
        await run_worker(
            WorkLane.IO,
            _read_or_fail,
            lambda: replace_bytes(
                backup / "camera-parameters.json",
                json.dumps(
                    [
                        {
                            "camera_id": camera,
                            "parameters": previous.model_dump(exclude_none=True),
                        }
                        for camera, previous, _ in plan
                    ]
                ).encode(),
            ),
        )
        previous_cameras = await call_camera("apply_recipe_cameras", plan)
        try:
            result = await run_worker(
                WorkLane.INFERENCE,
                _read_or_fail,
                lambda: _commit_complete(recipe, prepared, backup),
            )
        except Exception:
            await call_camera("restore_recipe_cameras", previous_cameras)
            raise
        state.add_log(
            "info",
            f"Inspection recipe {recipe.id} activated. Rollback backup {backup.name}",
        )
        return result
