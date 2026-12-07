"""Recipe regression tests use temporary JSON and fake model availability only."""

from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import settings
from app.models.auth import UserSession
from app.models.inspection_recipe import RecipeExport, RecipeInput
from app.models.system import SystemSettings
from app.services import inspection_recipes as service


def recipe_input(name="Production", order=None, mode="all"):
    return RecipeInput(
        name=name,
        description="Pipeline selection only",
        pipeline={
            "inspection_pipeline": order or ["classification", "rule-based"],
            "pipeline_execution": mode,
        },
    )


class RecipePersistenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="inspection-recipes-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_create_list_delete_persist_and_names_are_unique(self):
        second = service.create_recipe(self.root, recipe_input("Zulu"), "admin")
        first = service.create_recipe(self.root, recipe_input("Alpha"), "admin")
        self.assertEqual(
            [item.name for item in service.list_recipes(self.root)], ["Alpha", "Zulu"]
        )
        self.assertEqual(service.get_recipe(self.root, second.id), second)
        self.assertIsNotNone(first.created_at.tzinfo)
        with self.assertRaises(service.RecipeConflict):
            service.create_recipe(self.root, recipe_input("ALPHA"), "admin")
        service.delete_recipe(self.root, first.id)
        self.assertEqual(service.list_recipes(self.root), [second])
        with self.assertRaises(LookupError):
            service.delete_recipe(self.root, first.id)
        self.assertEqual(len(service.list_recipes(self.root)), 1)

    def test_export_import_is_portable_allowlist_without_audit_or_machine_paths(self):
        saved = service.create_recipe(
            self.root,
            recipe_input(
                "Portable", ["detection", "classification", "rule-based"], "filter"
            ),
            "private-admin-name",
        )
        exported = service.export_recipe(self.root, saved.id)
        payload = exported.model_dump(mode="json", exclude_none=True)
        self.assertEqual(set(payload), {"format", "version", "recipe"})
        self.assertEqual(set(payload["recipe"]), {"name", "description", "pipeline"})
        self.assertNotIn("private-admin-name", json.dumps(payload))
        self.assertNotIn(saved.id, json.dumps(payload))
        imported = RecipeExport.model_validate_json(exported.model_dump_json())
        service.delete_recipe(self.root, saved.id)
        restored = service.create_recipe(self.root, imported.recipe, "other-admin")
        self.assertNotEqual(restored.id, saved.id)
        self.assertEqual(restored.pipeline, saved.pipeline)

    def test_complete_recipe_uses_local_weight_identity_and_preserves_previous_config(self):
        from app.engines.ml_config import MLConfig
        from app.services import recipe_configuration as complete, ml_settings

        weights = self.root / "private-model.pt"
        weights.write_bytes(b"trusted model fixture")
        local_path = self.root / "ml-inspection.json"
        original = MLConfig(model_path=str(weights), device="cpu", channels=["h"], class_order=["A"], pass_classes=["A"], fail_classes=[], thresholds={"A": 0.2})
        local_path.write_text(original.model_dump_json(), encoding="utf8")
        request = recipe_input(order=["detection"])
        with patch.object(ml_settings, "configuration_path", return_value=local_path), patch.object(complete, "validate_ml_available"):
            item = complete.snapshot(request, {"connected": {}, "config": {"cameras": []}})
            item.configuration.models["detection"].configuration["thresholds"] = {"A": 0.4}
            saved = service.create_recipe(self.root, item, "admin")
            exported = service.export_recipe(self.root, saved.id)
            self.assertEqual(exported.version, 2)
            self.assertNotIn("private-model", exported.model_dump_json())
            plan = complete.prepare(exported.recipe)
            with patch.object(ml_settings, "save_configuration", side_effect=OSError("write failed")):
                with self.assertRaises(OSError):
                    complete.commit_models(plan, self.root / "rollback")
            self.assertEqual(ml_settings.read_configuration("detection").config, original)
            previous = complete.commit_models(plan, self.root / "rollback")
            self.assertEqual(ml_settings.read_configuration("detection").config.thresholds, {"A": 0.4})
            complete.restore_models(previous)
            self.assertEqual(ml_settings.read_configuration("detection").config, original)
            weights.write_bytes(b"different fixture weights")
            with self.assertRaisesRegex(ValueError, "checksum"):
                complete.prepare(exported.recipe)

    def test_invalid_imports_are_rejected_instead_of_ignoring_unknown_fields(self):
        valid = RecipeExport(recipe=recipe_input()).model_dump()
        for payload in (
            {**valid, "version": 2},
            {**valid, "model_path": "C:/private/model.pt"},
            {**valid, "recipe": {**valid["recipe"], "output_directory": "/private"}},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                RecipeExport.model_validate(payload)
        for order in ([], ["detection", "detection"], ["unknown"]):
            with self.subTest(order=order), self.assertRaises(ValidationError):
                RecipeInput(name="Invalid", pipeline={"inspection_pipeline": order})
        for name in ("   ", "Bad\nName", "A" * 81):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                recipe_input(name)

    def test_corrupt_inventory_is_preserved_and_mutations_fail_closed(self):
        path = self.root / "inspection_recipes.json"
        original = b'{"version": 42, "private": "preserve"}'
        path.write_bytes(original)
        for operation in (
            lambda: service.list_recipes(self.root),
            lambda: service.create_recipe(self.root, recipe_input(), "admin"),
            lambda: service.delete_recipe(self.root, "a" * 32),
        ):
            with self.assertRaises(service.RecipeInventoryError):
                operation()
            self.assertEqual(path.read_bytes(), original)

    def test_failed_atomic_write_keeps_previous_inventory(self):
        service.create_recipe(self.root, recipe_input(), "admin")
        path = self.root / "inspection_recipes.json"
        previous = path.read_bytes()
        with (
            patch(
                "app.persistence.files.os.replace",
                side_effect=PermissionError("readonly"),
            ),
            self.assertRaises(PermissionError),
        ):
            service.create_recipe(self.root, recipe_input("Second"), "admin")
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_concurrent_creates_do_not_lose_recipes(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(
                executor.map(
                    lambda index: service.create_recipe(
                        self.root, recipe_input(f"Recipe {index}"), "admin"
                    ),
                    range(16),
                )
            )
        self.assertEqual(len(service.list_recipes(self.root)), 16)

    def test_inventory_limit_is_enforced(self):
        with patch.object(service, "MAXIMUM_RECIPES", 1):
            service.create_recipe(self.root, recipe_input(), "admin")
            with self.assertRaises(service.RecipeConflict):
                service.create_recipe(self.root, recipe_input("Too many"), "admin")


class RecipeEndpointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="recipe-api-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.enterContext(patch.object(settings, "storage_root", temporary.name))
        from app.api.endpoints import inspection_recipes, system
        from app.services import system_state

        self.api = inspection_recipes
        self.system = system
        self.state = system_state
        self.enterContext(patch.object(self.state, "MODE", "SETUP"))
        self.enterContext(
            patch.object(
                self.state,
                "REQUEST_SESSION",
                ContextVar("recipe-test-session", default=None),
            )
        )
        self.enterContext(
            patch.object(
                self.state,
                "SESSION",
                UserSession(username="admin", role="Administrator", logged_in=True),
            )
        )
        self.original = SystemSettings(
            station_name="Retained station", output_directory="/selected/data"
        )
        self.enterContext(patch.object(self.state, "SYSTEM_SETTINGS", self.original))
        self.logs = self.enterContext(patch.object(self.state, "add_log"))
        self.camera = self.enterContext(
            patch(
                "app.core.camera_operations.camera_inspection_active",
                return_value=False,
            )
        )
        self.enterContext(patch("app.services.jobs.JOBS", {}))
        self.enterContext(patch("app.services.jobs.TASKS", {}))
        self.persist = self.enterContext(patch.object(system, "persist_settings"))
        self.validate = self.enterContext(patch.object(system, "validate_ml_available"))

    def test_activation_reuses_model_validation_persistence_and_preserves_other_settings(
        self,
    ):
        saved = self.api.create_inspection_recipe(
            recipe_input(
                order=["classification", "detection", "rule-based"], mode="filter"
            )
        )
        result = self.api._activate_recipe(saved.id)
        self.assertEqual(
            result.inspection_pipeline, ["classification", "detection", "rule-based"]
        )
        self.assertEqual(result.pipeline_execution, "filter")
        self.assertEqual(result.station_name, "Retained station")
        self.assertEqual(result.output_directory, "/selected/data")
        self.assertEqual(result.inspection_model_type, "both")
        self.assertEqual(result.ml_model_type, "classification")
        self.assertEqual(
            [call.args[0] for call in self.validate.call_args_list],
            ["classification", "detection"],
        )
        self.persist.assert_called_once()
        self.assertIs(self.state.SYSTEM_SETTINGS, result)

    def test_missing_model_keeps_existing_pipeline_unchanged(self):
        saved = self.api.create_inspection_recipe(recipe_input())
        self.validate.side_effect = ValueError("Model not found")
        with self.assertRaises(HTTPException) as context:
            self.api._activate_recipe(saved.id)
        self.assertEqual(context.exception.status_code, 422)
        self.persist.assert_not_called()
        self.assertIs(self.state.SYSTEM_SETTINGS, self.original)

    def test_active_jobs_camera_and_pending_tasks_block_activation(self):
        saved = self.api.create_inspection_recipe(recipe_input())
        for target, value in (
            ("app.services.jobs.JOBS", {"job": SimpleNamespace(status="running")}),
            ("app.services.jobs.TASKS", {"task": SimpleNamespace(done=lambda: False)}),
        ):
            with patch(target, value), self.assertRaises(HTTPException) as context:
                self.api._activate_recipe(saved.id)
            self.assertEqual(context.exception.status_code, 409)
        self.camera.return_value = True
        with self.assertRaises(HTTPException) as context:
            self.api._activate_recipe(saved.id)
        self.assertEqual(context.exception.status_code, 409)
        self.persist.assert_not_called()

    def test_operator_cannot_manage_or_activate_recipes(self):
        saved = self.api.create_inspection_recipe(recipe_input())
        self.state.SESSION = UserSession(
            username="operator", role="Operator", logged_in=True
        )
        for operation in (
            lambda: self.api.list_inspection_recipes(),
            lambda: self.api.create_inspection_recipe(recipe_input("Forbidden")),
            lambda: self.api.import_inspection_recipe(
                RecipeExport(recipe=recipe_input("Import"))
            ),
            lambda: self.api.delete_inspection_recipe(saved.id),
            lambda: self.api.export_inspection_recipe(saved.id),
            lambda: self.api._activate_recipe(saved.id),
        ):
            with self.assertRaises(HTTPException) as context:
                operation()
            self.assertEqual(context.exception.status_code, 403)
        self.persist.assert_not_called()
        self.assertEqual(len(service.list_recipes(self.root)), 1)

    def test_auto_mode_rejects_mutation_and_unknown_recipe_is_404(self):
        self.state.MODE = "AUTO"
        with self.assertRaises(HTTPException) as context:
            self.api.create_inspection_recipe(recipe_input())
        self.assertEqual(context.exception.status_code, 409)
        self.state.MODE = "SETUP"
        with self.assertRaises(HTTPException) as context:
            self.api._activate_recipe("missing")
        self.assertEqual(context.exception.status_code, 404)

    def test_import_export_routes_omit_private_audit_and_report_storage_errors(self):
        imported = self.api.import_inspection_recipe(
            RecipeExport(recipe=recipe_input())
        )
        response = self.api.export_inspection_recipe(imported.id)
        self.assertEqual(response.media_type, "application/json")
        self.assertNotIn("created_by", response.body.decode())
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertEqual(self.api.list_inspection_recipes().maximum, 100)
        with patch.object(service, "list_recipes", side_effect=OSError("private path")):
            with self.assertRaises(HTTPException) as context:
                self.api.list_inspection_recipes()
            self.assertEqual(context.exception.status_code, 503)
            self.assertNotIn("private path", str(context.exception.detail))

    def test_http_routes_keep_request_identity_when_activation_enters_worker(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.api import routes

        app = FastAPI()
        app.include_router(routes.router)
        with (
            patch(
                "app.services.auth_sessions.session_user",
                side_effect=lambda _token: self.state.SESSION,
            ),
            TestClient(app) as client,
        ):
            base = "/api/v1/config/inspection-recipes"
            created = client.post(base, json=recipe_input().model_dump())
            self.assertEqual(created.status_code, 201, created.text)
            identifier = created.json()["id"]
            self.assertEqual(client.get(base).json()["recipes"][0]["id"], identifier)
            active = client.post(f"{base}/{identifier}/activate")
            self.assertEqual(active.status_code, 200, active.text)
            self.assertEqual(
                active.json()["inspection_pipeline"], ["classification", "rule-based"]
            )
            exported = client.get(f"{base}/{identifier}/export")
            self.assertEqual(exported.status_code, 200, exported.text)
            self.assertEqual(client.delete(f"{base}/{identifier}").status_code, 200)
            self.assertEqual(
                client.post(f"{base}/import", json=exported.json()).status_code, 201
            )
            self.state.SESSION = UserSession()
            self.assertEqual(client.get(base).status_code, 403)
            self.assertEqual(
                client.post(base, json=recipe_input().model_dump()).status_code, 403
            )


if __name__ == "__main__":
    unittest.main()
