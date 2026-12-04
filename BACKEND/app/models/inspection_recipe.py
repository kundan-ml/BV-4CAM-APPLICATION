"""Portable inspection pipeline recipes, deliberately excluding machine paths."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

InspectionStage = Literal["detection", "classification", "rule-based"]


class RecipePipeline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inspection_pipeline: list[InspectionStage] = Field(min_length=1, max_length=3)
    pipeline_execution: Literal["all", "filter"] = "all"

    @field_validator("inspection_pipeline")
    @classmethod
    def unique_stages(cls, value: list[InspectionStage]) -> list[InspectionStage]:
        if len(value) != len(set(value)):
            raise ValueError("Select each inspection model only once")
        return value


class RecipeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    pipeline: RecipePipeline

    @field_validator("name", "description")
    @classmethod
    def clean_text(cls, value: str) -> str:
        value = value.strip()
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Recipe text must not contain control characters")
        return value

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        if not value:
            raise ValueError("Enter a recipe name")
        return value


class InspectionRecipe(RecipeInput):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    created_at: datetime
    created_by: str = Field(max_length=100)


class RecipeExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["bv4cam-inspection-pipeline"] = "bv4cam-inspection-pipeline"
    version: Literal[1] = 1
    recipe: RecipeInput


class RecipeList(BaseModel):
    recipes: list[InspectionRecipe]
    maximum: int


class RecipeDeletion(BaseModel):
    deleted: str
