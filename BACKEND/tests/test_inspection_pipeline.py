import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

from app.core.engine_workers import EngineWorkers
from app.core.inspection_mode import ml_only
from app.engines import pipeline
from app.models.system import SystemSettings
from app.services import system_state


class InspectionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.workers = EngineWorkers()
        self.enterContext(patch.object(pipeline, "engine_workers", self.workers))
        self.calls = []

    def tearDown(self):
        with self.workers.reset():
            pass

    def run_pipeline(self, order, statuses, mode="all", partial=False):
        self.enterContext(
            patch.object(
                system_state,
                "SYSTEM_SETTINGS",
                SystemSettings(inspection_pipeline=order, pipeline_execution=mode),
            )
        )

        def engine(name):
            if name == "pipeline":
                return pipeline.PipelineEngine()

            def inspect(images):
                self.calls.append(name)
                status = statuses[name]
                if isinstance(status, Exception):
                    raise status
                return {
                    "status": status,
                    "defects": [{"name": name, "confidence": 0.9}]
                    if status == "NOK"
                    else [],
                    "measurements": {},
                }

            return SimpleNamespace(inspect_lens=inspect, inspect_available=inspect)

        self.enterContext(patch.object(pipeline.engines, "get", side_effect=engine))
        method = (
            pipeline.PipelineEngine().inspect_available
            if partial
            else pipeline.PipelineEngine().inspect_lens
        )
        return method({"h": "fixture"})

    def test_all_three_execute_in_exact_configured_order(self):
        result = self.run_pipeline(
            ["classification", "detection", "rule-based"],
            {"classification": "OK", "yolov8": "NOK", "halcon": "WARN"},
        )
        self.assertEqual(self.calls, ["classification", "yolov8", "halcon"])
        self.assertEqual(result["status"], "NOK")
        self.assertEqual(result["defects"][0]["source_engine"], "ml")
        self.assertIn("rule-based_ms", result["measurements"])

    def test_pipeline_defects_keep_the_existing_public_result_contract(self):
        from app.services.halcon_adapter import _NativeFrameResult

        result = self.run_pipeline(
            ["classification", "rule-based"], {"classification": "NOK", "halcon": "NOK"}
        )
        validated = _NativeFrameResult.model_validate(result)
        self.assertEqual(
            [item.source_engine for item in validated.defects], ["ml", "rule-based"]
        )

    def test_filter_stops_on_first_nok_and_reports_skipped_stages(self):
        result = self.run_pipeline(
            ["detection", "classification", "rule-based"], {"yolov8": "NOK"}, "filter"
        )
        self.assertEqual(self.calls, ["yolov8"])
        self.assertEqual(
            result["measurements"]["pipeline_skipped"], "classification,rule-based"
        )

    def test_camera_adapter_runs_ml_pipeline_with_one_available_illumination(self):
        from app.services.halcon_adapter import inspect_frame_paths

        self.run_pipeline(
            ["classification", "detection"],
            {"classification": "OK", "yolov8": "OK"},
            partial=True,
        )
        self.calls.clear()
        result = inspect_frame_paths({"h": __file__}, allow_partial=True)
        self.assertEqual(self.calls, ["classification", "yolov8"])
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["measurements"]["inspected_channels"], "h")

    def test_pipeline_including_halcon_requires_real_four_channel_input(self):
        from app.services.halcon_adapter import inspect_frame_paths

        self.enterContext(
            patch.object(
                system_state,
                "SYSTEM_SETTINGS",
                SystemSettings(inspection_pipeline=["detection", "rule-based"]),
            )
        )
        with self.assertRaisesRegex(ValueError, "requires all four"):
            inspect_frame_paths({"h": __file__}, allow_partial=True)

    def test_warning_continues_and_is_not_lost(self):
        result = self.run_pipeline(
            ["classification", "detection"],
            {"classification": "WARN", "yolov8": "OK"},
            "filter",
            partial=True,
        )
        self.assertEqual(self.calls, ["classification", "yolov8"])
        self.assertEqual(result["status"], "WARN")

    def test_model_error_is_not_a_pass_or_fallback(self):
        with self.assertRaisesRegex(RuntimeError, "model unavailable"):
            self.run_pipeline(
                ["classification", "rule-based"],
                {"classification": RuntimeError("model unavailable")},
            )
        self.assertEqual(self.calls, ["classification"])

    def test_one_selected_model_and_legacy_compatibility(self):
        result = self.run_pipeline(["classification"], {"classification": "OK"})
        self.assertEqual(result["status"], "OK")
        settings = system_state.SYSTEM_SETTINGS
        self.assertEqual(
            (settings.inspection_model_type, settings.ml_model_type),
            ("ml", "classification"),
        )
        self.assertIsNone(SystemSettings().inspection_pipeline)

    def test_empty_duplicate_and_unknown_models_are_rejected(self):
        for order in ([], ["detection", "detection"], ["unknown"]):
            with self.assertRaises(ValidationError):
                SystemSettings(inspection_pipeline=order)

    def test_halcon_startup_is_required_when_present_in_pipeline(self):
        for order, expected in [
            (["detection", "classification"], True),
            (["detection", "rule-based"], False),
            ([], False),
            ([["invalid"]], False),
        ]:
            with patch(
                "app.core.inspection_mode.saved_inspection_settings",
                return_value={"inspection_pipeline": order},
            ):
                self.assertEqual(ml_only(SimpleNamespace()), expected)

    def test_settings_validate_both_selected_ml_families_before_persisting(self):
        from app.api.endpoints import system

        self.enterContext(
            patch.object(system_state, "SYSTEM_SETTINGS", SystemSettings())
        )
        self.enterContext(patch.object(system, "_require_setup"))
        self.enterContext(patch.object(system, "_require"))
        self.enterContext(patch.object(system_state, "add_log"))
        self.enterContext(
            patch(
                "app.core.camera_operations.camera_inspection_active",
                return_value=False,
            )
        )
        self.enterContext(patch("app.services.jobs.JOBS", {}))
        self.enterContext(patch("app.services.jobs.TASKS", {}))
        validate = self.enterContext(patch.object(system, "validate_ml_available"))
        persist = self.enterContext(patch.object(system, "persist_settings"))
        request = SystemSettings(
            inspection_pipeline=["classification", "detection", "rule-based"]
        )
        self.assertIs(system.put_settings(request), request)
        self.assertEqual(
            [call.args[0] for call in validate.call_args_list],
            ["classification", "detection"],
        )
        persist.assert_called_once()

    def test_reordering_is_blocked_while_an_inspection_is_running(self):
        from fastapi import HTTPException
        from app.api.endpoints import system

        self.enterContext(
            patch.object(
                system_state,
                "SYSTEM_SETTINGS",
                SystemSettings(
                    inspection_pipeline=["detection", "rule-based", "classification"]
                ),
            )
        )
        self.enterContext(patch.object(system, "_require_setup"))
        self.enterContext(patch.object(system, "_require"))
        self.enterContext(
            patch(
                "app.core.camera_operations.camera_inspection_active",
                return_value=False,
            )
        )
        self.enterContext(
            patch(
                "app.services.jobs.JOBS", {"active": SimpleNamespace(status="running")}
            )
        )
        request = SystemSettings(
            inspection_pipeline=["detection", "classification", "rule-based"]
        )
        with self.assertRaises(HTTPException) as failure:
            system.put_settings(request)
        self.assertEqual(failure.exception.status_code, 409)
