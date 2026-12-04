"""Atomic, bounded station-local recipe inventory with portable exports.

Recipes contain only pipeline order and execution policy. Weight files,
thresholds, camera settings, storage locations, users and licences remain in
their existing validated configuration stores and are never exported here.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.models.inspection_recipe import InspectionRecipe, RecipeExport, RecipeInput
from app.persistence.files import replace_bytes

MAXIMUM_RECIPES = 100
MAXIMUM_FILE_BYTES = 512 * 1024
_LOCK = threading.RLock()


class RecipeConflict(ValueError):
    """A recipe with the same name exists, or the inventory is full."""


class RecipeInventoryError(OSError):
    """The existing inventory cannot be safely read; never reset it silently."""


class _Inventory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    recipes: list[InspectionRecipe] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique_entries(self):
        if len({item.id for item in self.recipes}) != len(self.recipes) or len(
            {item.name.casefold() for item in self.recipes}
        ) != len(self.recipes):
            raise ValueError("Recipe identifiers and names must be unique")
        return self


def _path(root: Path) -> Path:
    return root / "inspection_recipes.json"


def _read(root: Path) -> _Inventory:
    path = _path(root)
    if not path.exists():
        return _Inventory()
    try:
        if path.stat().st_size > MAXIMUM_FILE_BYTES:
            raise ValueError("Recipe inventory exceeds the supported size")
        return _Inventory.model_validate_json(path.read_bytes())
    except (OSError, ValueError, ValidationError) as error:
        raise RecipeInventoryError(
            "Cannot read the recipe inventory. Existing recipes were preserved; "
            "restore a valid backup or contact the administrator."
        ) from error


def list_recipes(root: Path) -> list[InspectionRecipe]:
    with _LOCK:
        return sorted(_read(root).recipes, key=lambda item: item.name.casefold())


def get_recipe(root: Path, identifier: str) -> InspectionRecipe:
    with _LOCK:
        for recipe in _read(root).recipes:
            if recipe.id == identifier:
                return recipe
    raise LookupError("Inspection recipe not found")


def create_recipe(root: Path, request: RecipeInput, username: str) -> InspectionRecipe:
    with _LOCK:
        inventory = _read(root)
        if len(inventory.recipes) >= MAXIMUM_RECIPES:
            raise RecipeConflict("Recipe limit reached. Delete an unused recipe first.")
        if any(
            item.name.casefold() == request.name.casefold()
            for item in inventory.recipes
        ):
            raise RecipeConflict("A recipe with this name already exists")
        recipe = InspectionRecipe(
            **request.model_dump(),
            id=uuid4().hex,
            created_at=datetime.now(timezone.utc),
            created_by=username,
        )
        inventory.recipes.append(recipe)
        replace_bytes(_path(root), inventory.model_dump_json(indent=2).encode("utf-8"))
        return recipe


def delete_recipe(root: Path, identifier: str) -> None:
    with _LOCK:
        inventory = _read(root)
        remaining = [item for item in inventory.recipes if item.id != identifier]
        if len(remaining) == len(inventory.recipes):
            raise LookupError("Inspection recipe not found")
        inventory.recipes = remaining
        replace_bytes(_path(root), inventory.model_dump_json(indent=2).encode("utf-8"))


def export_recipe(root: Path, identifier: str) -> RecipeExport:
    recipe = get_recipe(root, identifier)
    # Construct an explicit allowlist, excluding server identity and audit data.
    return RecipeExport(
        recipe=RecipeInput(
            name=recipe.name,
            description=recipe.description,
            pipeline=recipe.pipeline,
        )
    )
