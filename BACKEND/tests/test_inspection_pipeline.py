import tempfile
import unittest
from pathlib import Path
from threading import Barrier, current_thread
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

from app.core.engine_workers import EngineWorkers
from app.core.inspection_mode import ml_only
from app.engines import pipeline
from app.models.system import SystemSettings
from app.persistence.files import replace_bytes
from app.services import ml_settings, system_state


class InspectionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.workers = EngineWorkers()
        self.enterContext(patch.object(pipeline, "engine_workers", self.workers))
        self.calls = []
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.snapshot_paths = {
            stage: Path(directory) / f"{stage}.json"
            for stage in ("detection", "classification")
        }
        for path in self.snapshot_paths.values():
            path.write_text("fixture", encoding="utf-8")
        pipeline._read_configuration_snapshot.cache_clear()
        self.enterContext(
            patch.object(
                ml_settings,
                "configuration_path",
                side_effect=self.snapshot_paths.__getitem__,
            )
        )
        self.configurations = {
            "detection": {
                "model_path": r"C:\private\weights\detector.pt",
                "python_executable": r"C:\private\python.exe",
                "channels": ["h", "d"],
                "device": "auto",
                "confidence": 0.2,
            },
            "classification": {
                "model_path": r"C:\private\weights\classifier.keras",
                "python_executable": r"C:\private\python.exe",
                "channels": ["h"],
                "device": "cpu",
                "classes": [{"code": "A", "threshold": 0.5}],
            },
        }
        self.read_config = self.enterContext(
            patch.object(
                ml_settings,
                "read_configuration",
                side_effect=lambda stage: SimpleNamespace(
                    config=SimpleNamespace(
                        model_dump=lambda **_: dict(self.configurations[stage])
                    )
                ),
            )
        )

    def tearDown(self):
        with self.workers.reset():
            pass

    def run_pipeline(
        self,
        order,
        statuses,
        mode="all",
        partial=False,
        measurements=None,
        engine_field=True,
        on_inspect=None,
    ):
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
                if on_inspect is not None:
                    on_inspect(name)
                status = statuses[name]
                if isinstance(status, Exception):
                    raise status
                return {
                    "status": status,
                    "defects": [{"name": name, "confidence": 0.9}]
                    if status == "NOK"
                    else [],
                    "measurements": (measurements or {}).get(name, {}),
                    **({"engine": f"{name}-fixture-v1"} if engine_field else {}),
                }

            return SimpleNamespace(
                inspect_lens=inspect,
                inspect_available=inspect,
                version=f"{name}-adapter-v1",
            )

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

    def test_parallel_runs_all_three_on_distinct_threads_and_merges_in_display_order(self):
        barrier = Barrier(3, timeout=5)
        threads = {}

        def rendezvous(name):
            threads[name] = current_thread().name
            barrier.wait()

        order = ["classification", "detection", "rule-based"]
        trace = self.run_pipeline(
            order,
            {"classification": "OK", "yolov8": "NOK", "halcon": "WARN"},
            "parallel",
            on_inspect=rendezvous,
        )["measurements"]
        self.assertEqual(len(set(threads.values())), 3)
        self.assertEqual(trace["pipeline_executed"], ",".join(order))
        self.assertEqual(trace["pipeline_skipped"], "")
        self.assertEqual(trace["rule-based_status"], "WARN")

    def test_execution_trace_is_scalar_typed_and_does_not_expose_private_paths(self):
        from app.services.halcon_adapter import _NativeFrameResult

        result = self.run_pipeline(
            ["detection", "classification", "rule-based"],
            {"yolov8": "OK", "classification": "NOK", "halcon": "OK"},
        )
        trace = _NativeFrameResult.model_validate(result).measurements
        self.assertEqual(trace["detection_execution"], "executed")
        self.assertEqual(trace["classification_findings"], 1)
        self.assertEqual(trace["detection_configured_model"], "detector.pt")
        self.assertEqual(trace["classification_configured_model"], "classifier.keras")
        self.assertEqual(trace["detection_engine"], "yolov8-fixture-v1")
        self.assertEqual(trace["rule-based_configuration_state"], "unavailable")
        self.assertEqual(len(trace["detection_configuration_sha256"]), 64)
        self.assertEqual(len(trace["pipeline_configuration_sha256"]), 64)
        self.assertNotIn("private", str(trace))
        self.assertNotIn("python.exe", str(trace))
        self.assertNotIn("loaded", str(trace))

    def test_native_payload_without_engine_keeps_the_actual_adapter_version(self):
        trace = self.run_pipeline(["rule-based"], {"halcon": "OK"}, engine_field=False)[
            "measurements"
        ]
        self.assertEqual(trace["rule-based_engine"], "halcon-adapter-v1")

    def test_fingerprint_is_stable_across_relocation_and_changes_with_threshold(self):
        original = pipeline._configuration_snapshot("detection")
        self.configurations["detection"]["model_path"] = "/another/place/detector.pt"
        self.configurations["detection"]["python_executable"] = "/another/python"
        # Production saves replace the file atomically. Rapid in-place writes
        # in a Windows temp directory can share the original stat metadata.
        replace_bytes(self.snapshot_paths["detection"], b"moved")
        moved = pipeline._configuration_snapshot("detection")
        self.assertEqual(original, moved)
        self.assertEqual(self.read_config.call_count, 2)
        self.configurations["detection"]["confidence"] = 0.3
        replace_bytes(self.snapshot_paths["detection"], b"changed")
        changed = pipeline._configuration_snapshot("detection")
        self.assertEqual(self.read_config.call_count, 3)
        self.assertNotEqual(
            original["configuration_sha256"], changed["configuration_sha256"]
        )

    def test_unchanged_frames_reuse_configuration_digest_without_reopening_json(self):
        first = pipeline._configuration_snapshot("classification")
        again = pipeline._configuration_snapshot("classification")
        self.assertEqual(first, again)
        self.assertEqual(self.read_config.call_count, 1)
        first["configured_model"] = "must-not-poison-cache.keras"
        self.assertEqual(
            pipeline._configuration_snapshot("classification")["configured_model"],
            "classifier.keras",
        )
        self.snapshot_paths["classification"].write_text("new config", encoding="utf-8")
        pipeline._configuration_snapshot("classification")
        self.assertEqual(self.read_config.call_count, 2)

    def test_filter_does_not_fabricate_skipped_verdicts_or_timings(self):
        trace = self.run_pipeline(
            ["detection", "classification", "rule-based"],
            {"yolov8": "NOK"},
            "filter",
            measurements={
                "yolov8": {"classification_status": "OK", "classification_ms": 0}
            },
        )["measurements"]
        self.assertEqual(trace["classification_execution"], "skipped")
        self.assertEqual(
            trace["classification_skip_reason"], "Stopped after detection returned NOK"
        )
        self.assertNotIn("classification_status", trace)
        self.assertNotIn("classification_ms", trace)
        self.assertNotIn("rule-based_status", trace)
        self.assertEqual(self.calls, ["yolov8"])

    def test_reported_model_mismatch_does_not_claim_matching_configuration(self):
        trace = self.run_pipeline(
            ["detection"],
            {"yolov8": "OK"},
            measurements={"yolov8": {"ml_model": r"D:\other\different.pt"}},
        )["measurements"]
        self.assertEqual(trace["detection_model"], "different.pt")
        self.assertEqual(trace["detection_configuration_state"], "model-mismatch")
        self.assertNotIn("detection_configuration_sha256", trace)

    def test_observability_failure_does_not_replace_engine_error_handling(self):
        with patch.object(
            ml_settings, "read_configuration", side_effect=OSError("private")
        ):
            result = self.run_pipeline(["detection"], {"yolov8": "OK"})
        self.assertEqual(result["status"], "OK")
        self.assertEqual(
            result["measurements"]["detection_configuration_state"], "unavailable"
        )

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
            inspection_pipeline=["classification", "detection", "rule-based"],
            detection_profile="tiled",
        )
        self.assertIs(system.put_settings(request), request)
        self.assertEqual(
            [(call.args, call.kwargs) for call in validate.call_args_list],
            [
                (("classification",), {}),
                (("detection",), {"detection_profile": "tiled"}),
            ],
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
