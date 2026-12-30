"""Versioned inspection recipes with portable configuration sections."""

from datetime import datetime
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from app.engines.ml_config import DetectionProfile
from app.models.hardware import CameraParameters, Channel
from app.models.system import PipelineExecution

InspectionStage = Literal["detection", "classification", "rule-based"]


class RecipePipeline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inspection_pipeline: list[InspectionStage] = Field(min_length=1, max_length=3)
    pipeline_execution: PipelineExecution = "all"
    detection_profile: DetectionProfile = "standard"

    @field_validator("inspection_pipeline")
    @classmethod
    def unique_stages(cls, value: list[InspectionStage]) -> list[InspectionStage]:
        if len(value) != len(set(value)):
            raise ValueError("Select each inspection model only once")
        return value


class RecipeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weights_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    configuration: dict[str, JsonValue] = Field(max_length=24)


class RecipeCamera(BaseModel):
    model_config = ConfigDict(extra="forbid")

    head: int = Field(ge=1, le=4)
    channel: Channel
    parameters: CameraParameters


class RecipeConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: dict[Literal["classification", "detection"], RecipeModel] = Field(
        default_factory=dict, max_length=2
    )
    cameras: list[RecipeCamera] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def validate_camera_slots(self):
        if len({(entry.head, entry.channel) for entry in self.cameras}) != len(
            self.cameras
        ):
            raise ValueError("Camera slots in the recipe must be unique")
        return self


class RecipeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    pipeline: RecipePipeline
    configuration: RecipeConfiguration | None = None

    @model_validator(mode="after")
    def validate_sections(self):
        if self.configuration is not None and set(self.configuration.models) != set(
            self.pipeline.inspection_pipeline
        ) - {"rule-based"}:
            raise ValueError("Provide configuration for each selected ML model")
        return self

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
    version: Literal[1, 2] = 1
    recipe: RecipeInput

    @model_validator(mode="after")
    def validate_version(self):
        if (self.version == 2) != (self.recipe.configuration is not None):
            raise ValueError("Recipe version does not match its configuration sections")
        return self


class RecipeList(BaseModel):
    recipes: list[InspectionRecipe]
    maximum: int


class RecipeDeletion(BaseModel):
    deleted: str
