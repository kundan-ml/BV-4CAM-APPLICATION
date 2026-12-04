"""Named pipeline recipes; activation reuses the existing settings safety gates."""

from collections.abc import Callable
from typing import TypeVar

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from app.api.dependencies import _require, _require_setup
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
from app.services import system_state as state

router = APIRouter(prefix="/config/inspection-recipes")
T = TypeVar("T")


def _read_or_fail(callback: Callable[[], T]) -> T:
    try:
        return callback()
    except recipes.RecipeConflict as error:
        raise HTTPException(409, str(error)) from error
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except OSError as error:
        raise HTTPException(
            503, "Recipe storage is unavailable; existing data was preserved"
        ) from error


@router.get("", response_model=RecipeList)
def list_inspection_recipes():
    _require("Service")
    return RecipeList(
        recipes=_read_or_fail(lambda: recipes.list_recipes(settings.storage_path)),
        maximum=recipes.MAXIMUM_RECIPES,
    )


@router.post("", response_model=InspectionRecipe, status_code=201)
def create_inspection_recipe(request: RecipeInput):
    _require_setup()
    _require("Administrator")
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


@router.post("/import", response_model=InspectionRecipe, status_code=201)
def import_inspection_recipe(request: RecipeExport):
    return create_inspection_recipe(request.recipe)


@router.get("/{identifier}/export", response_model=RecipeExport)
def export_inspection_recipe(identifier: str):
    _require("Service")
    payload = _read_or_fail(
        lambda: recipes.export_recipe(settings.storage_path, identifier)
    )
    return JSONResponse(
        payload.model_dump(mode="json"),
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


@router.post("/{identifier}/activate", response_model=SystemSettings)
async def activate_inspection_recipe(identifier: str):
    _require_setup()
    _require("Administrator")
    # Serialize with accepted single-frame inference, as model configuration does.
    # Existing put_settings rejects active jobs/camera work and validates models.
    return await run_worker(WorkLane.INFERENCE, _activate_recipe, identifier)
