"""Torch-free ML regressions: real pipeline, fake predictions, disposable files."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core.config import settings
from app.core.inspection_mode import ml_only
from app.engines.combined import CombinedEngine
from app.engines.ml_config import MLConfig, detection_ini_text, parse_ml_configuration
from app.engines.ml_process import MLWorker
from app.engines.yolov8 import YoloV8Engine
from app.models.auth import UserSession
from app.models.inspection import DefectPrediction
from app.models.system import SystemSettings
from app.recording.images import defects_for_illumination
from fastapi import HTTPException


class MLInspectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ml-integration-")
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(settings, "storage_root", str(self.root)))
        self.stack.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        from app.api.endpoints import system
        from app.services import halcon_adapter, system_state

        self.adapter, self.state, self.system = halcon_adapter, system_state, system
        self.stack.enter_context(
            patch.object(self.state, "SYSTEM_SETTINGS", SystemSettings())
        )
        self.stack.enter_context(
            patch.object(
                self.state,
                "SESSION",
                UserSession(username="fixture", role="Administrator", logged_in=True),
            )
        )
        self.stack.enter_context(patch.object(self.state, "MODE", "SETUP"))
        config = json.loads(
            (Path(__file__).parents[1] / "config/ml-inspection.json").read_text()
        )
        self.config = MLConfig.model_validate(config)
        self.paths = {}
        for channel in ("h", "d", "n", "p"):
            path = self.root / f"frame.{channel}.bmp"
            path.write_bytes(b"fake-image-pixels")
            self.paths[channel] = str(path)

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def predict(self, rows):
        data = SimpleNamespace(cpu=lambda: SimpleNamespace(tolist=lambda: rows))
        model = Mock()
        model.predict.return_value = [SimpleNamespace(boxes=SimpleNamespace(data=data))]
        engine = YoloV8Engine()
        self.stack.enter_context(
            patch.object(engine, "_load_model", return_value=model)
        )
        self.stack.enter_context(
            patch.dict(
                sys.modules,
                {
                    "cv2": SimpleNamespace(
                        IMREAD_COLOR=1,
                        imread=lambda *_: SimpleNamespace(shape=(100, 200, 3)),
                    ),
                    "numpy": SimpleNamespace(float32=float),
                },
            )
        )
        return engine.inspect_local(self.paths, self.config), model

    def test_predict_flags_thresholds_geometry_and_camera_identity(self):
        result, model = self.predict([[20, 10, 80, 60, 0.9, 3], [1, 1, 2, 2, 0.01, 0]])
        self.assertEqual(result["status"], "NOK")
        self.assertEqual(len(result["defects"]), 4)
        self.assertEqual({d["channel"] for d in result["defects"]}, set(self.paths))
        self.assertTrue(
            all(
                d["name"] == "ML:DB" and d["source_engine"] == "ml"
                for d in result["defects"]
            )
        )
        self.assertEqual(result["defects"][0]["bbox_xywh_norm"], [0.1, 0.1, 0.3, 0.5])
        self.assertEqual(model.predict.call_count, 4)
        args = model.predict.call_args.kwargs
        self.assertEqual(
            (args["imgsz"], args["conf"], args["iou"], args["augment"], args["half"]),
            (1536, 0.005, 0.4, True, False),
        )
        self.assertFalse(args["save"])
        self.assertEqual(result["measurements"]["width_px"], 200)

    def test_pass_classes_are_not_promoted_to_failures(self):
        result, _ = self.predict([[20, 10, 80, 60, 0.8, 0]])
        self.assertEqual(result["status"], "OK")
        self.assertTrue(all(d["tolerance"] == "IT" for d in result["defects"]))
        self.assertEqual(result["defects"][0]["overlay_color"], "#35d982")

    def test_epoch49_ini_round_trip_and_mixed_verdicts_on_illumination_one(self):
        ini = Path(__file__).parents[1] / "config/ml-inspection.epoch49.ini"
        self.config = parse_ml_configuration(ini, ini.read_bytes())
        self.assertEqual(parse_ml_configuration(ini, detection_ini_text(self.config).encode()), self.config)
        self.assertEqual(self.config.pass_classes, ["AB", "CS", "DC", "FL", "TM"])
        self.assertEqual(len(self.config.class_order), 15)
        result, model = self.predict([
            [1, 1, 10, 10, 0.087, 0],  # AB, exactly at threshold
            [1, 1, 10, 10, 0.246, 1],  # BCE, below threshold
            [1, 1, 10, 10, 0.25, 10],  # LT, exactly at threshold
        ])
        self.assertEqual(result["status"], "NOK")
        self.assertEqual(result["measurements"]["camera_count"], 4)
        self.assertEqual(result["channel_statuses"], {"h": "NOK"})
        self.assertEqual([(d["name"], d["overlay_color"]) for d in result["defects"]],
                         [("ML:AB", "#35d982"), ("ML:LT", "#ff5252")])
        model.predict.assert_called_once()
        self.assertEqual(model.predict.call_args.kwargs["imgsz"], 1536)
        self.assertFalse(model.predict.call_args.kwargs["rect"])

    def test_epoch49_pass_classes_have_green_boxes_and_named_legend_entries(self):
        from app.services import status_legend

        ini = Path(__file__).parents[1] / "config/ml-inspection.epoch49.ini"
        self.config = parse_ml_configuration(ini, ini.read_bytes())
        names = {
            "AB": "Air bubble",
            "CS": "Cuvette scratch",
            "DC": "Dirty cuvette",
            "FL": "Folder Lens",
            "TM": "Toric mark",
        }
        result, _ = self.predict([
            [1, 1, 10, 10, self.config.thresholds[code], self.config.class_order.index(code)]
            for code in names
        ])
        self.assertEqual(result["status"], "OK")
        self.assertEqual(
            [(finding["name"], finding["overlay_color"]) for finding in result["defects"]],
            [(f"ML:{code}", "#35d982") for code in names],
        )
        path = self.root / "legend.json"
        path.write_text(json.dumps({"defects": [{
            "key": "ml-ab", "label": "ML · AB", "match_terms": ["ML:AB"],
            "color": "#123456", "symbol": "B", "outcome": "NOK",
        }]}), encoding="utf-8")
        with (
            patch.object(status_legend, "STATUS_LEGEND_PATH", path),
            patch("app.engines.ml_config.load_ml_config", return_value=self.config),
        ):
            legend = {item["key"]: item for item in status_legend.get_status_legend()["defects"]}
        for code, name in names.items():
            entry = legend[f"ml-{code.lower()}"]
            self.assertEqual((entry["label"], entry["outcome"]), (f"{code} · {name}", "OK"))
        self.assertEqual((legend["ml-ab"]["color"], legend["ml-ab"]["symbol"]), ("#123456", "B"))

    def test_no_detection_passes_by_default(self):
        result, _ = self.predict([])
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["defects"], [])
        self.assertEqual(result["measurements"]["ml_no_detection_channels"], "h,d,n,p")

    def test_invalid_model_output_never_becomes_ok(self):
        for rows in (
            [[1, 2, 4, 6, 0.9, 90]],
            [[0, 0, 0, 0, 0.9, 3]],
            [[1, 1, 2, 2, float("nan"), 3]],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.predict(rows)

    def test_invalid_config_and_missing_illumination_fail_explicitly(self):
        with self.assertRaises(ValueError):
            MLConfig.model_validate(
                {**self.config.model_dump(), "thresholds": {"AB": 0.001}}
            )
        with self.assertRaisesRegex(ValueError, "illumination missing"):
            YoloV8Engine().inspect_local({}, self.config)

    def test_both_combines_statuses_and_preserves_overlay_provenance(self):
        for rule_status, ml_status, expected in (
            ("OK", "OK", "OK"),
            ("OK", "NOK", "NOK"),
            ("NOK", "OK", "NOK"),
            ("OK", "WARN", "WARN"),
            ("NOK", "WARN", "NOK"),
        ):
            with self.subTest(rule=rule_status, ml=ml_status):
                native = Mock(
                    inspect_lens=Mock(
                        return_value={
                            "status": rule_status,
                            "defects": [{"name": "Native", "channel": "h"}],
                        }
                    )
                )
                ml = Mock(
                    inspect_lens=Mock(
                        return_value={
                            "status": ml_status,
                            "defects": [
                                {"name": "ML:DB", "channel": "d", "source_engine": "ml"}
                            ],
                        }
                    )
                )
                with patch(
                    "app.engines.combined.engines.get",
                    side_effect=lambda key: native if key == "halcon" else ml,
                ):
                    result = CombinedEngine().inspect_lens(self.paths)
                self.assertEqual(result["status"], expected)
                self.assertIsNone(result["defects"][0]["channel"])
                self.assertEqual(result["defects"][1]["channel"], "d")
                native.inspect_lens.assert_called_once_with(self.paths)
                ml.inspect_lens.assert_called_once_with(self.paths)

    def test_invalid_component_status_is_not_hidden_by_other_engine(self):
        with patch(
            "app.engines.combined.engines.get",
            return_value=Mock(
                inspect_lens=Mock(return_value={"status": "invalid", "defects": []})
            ),
        ):
            with self.assertRaisesRegex(ValueError, "valid inspection"):
                CombinedEngine().inspect_lens(self.paths)

    def test_saved_mode_routes_folder_and_frame_inspection_without_halcon_in_ml(self):
        for mode, key in (("rule-based", "halcon"), ("ml", "yolov8"), ("both", "both")):
            self.state.SYSTEM_SETTINGS.inspection_model_type = mode
            engine = Mock(
                inspect_lens=Mock(
                    return_value={"status": "OK", "defects": [], "measurements": {}}
                )
            )
            with patch.object(self.adapter.engines, "get", return_value=engine) as get:
                result = self.adapter.inspect_frame_paths(self.paths)
            get.assert_called_once_with(key)
            engine.inspect_lens.assert_called_once_with(self.paths)
            self.assertEqual(result["status"], "OK")

    def test_settings_mode_is_persisted_and_cannot_change_during_batch(self):
        from app.services import jobs

        request = self.state.SYSTEM_SETTINGS.model_copy(
            update={"inspection_model_type": "ml"}
        )
        with (
            patch.object(jobs, "JOBS", {"active": SimpleNamespace(status="running")}),
            patch.object(jobs, "TASKS", {}),
        ):
            with self.assertRaises(HTTPException) as error:
                self.system.put_settings(request)
            self.assertEqual(error.exception.status_code, 409)
        with (
            patch.object(jobs, "JOBS", {}),
            patch.object(jobs, "TASKS", {}),
            patch.object(self.system, "validate_ml_available"),
        ):
            result = self.system.put_settings(request)
        self.assertEqual(result.inspection_model_type, "ml")
        self.assertEqual(
            json.loads((self.root / "system_settings.json").read_text())[
                "inspection_model_type"
            ],
            "ml",
        )
        self.assertTrue((self.root / "Outbox/Machine/Settings.json").exists())

    def test_machine_settings_permissions_are_not_weakened(self):
        self.state.SESSION = UserSession(
            username="operator", role="Operator", logged_in=True
        )
        with self.assertRaises(HTTPException) as error:
            self.system.put_settings(SystemSettings(inspection_model_type="ml"))
        self.assertEqual(error.exception.status_code, 403)

    def test_ml_only_health_does_not_claim_halcon_is_ready(self):
        self.state.SYSTEM_SETTINGS.inspection_model_type = "ml"
        bridge = SimpleNamespace(
            version="dsm-halcon-unavailable", reason="No native runtime"
        )
        with (
            patch.object(self.system, "BRIDGE", bridge),
            patch.object(self.system, "validate_ml_available"),
        ):
            health = self.system.health()
        self.assertTrue(health["inspection_ready"])
        self.assertFalse(health["halcon_ready"])

    def test_health_checks_the_saved_tiled_profile_for_an_explicit_pipeline(self):
        self.state.SYSTEM_SETTINGS = SystemSettings(
            inspection_pipeline=["detection"], detection_profile="tiled"
        )
        with patch(
            "app.engines.ml_config.load_ml_config",
            side_effect=ValueError("Tiled configuration invalid"),
        ) as load:
            health = self.system.health()
        load.assert_called_once_with("tiled")
        self.assertFalse(health["inspection_ready"])
        self.assertEqual(health["inspection_error"], "Tiled configuration invalid")

    def test_ml_only_startup_decision_defaults_to_native_for_missing_or_invalid_settings(
        self,
    ):
        config = SimpleNamespace(storage_path=self.root)
        self.assertFalse(ml_only(config))
        path = self.root / "system_settings.json"
        path.write_text('{"inspection_model_type":"ml"}')
        self.assertTrue(ml_only(config))
        path.write_text("{invalid")
        self.assertFalse(ml_only(config))

    def test_recording_uses_shared_native_geometry_and_only_matching_ml_camera(self):
        native = DefectPrediction(name="Native", confidence=1, channel="h")
        ml = DefectPrediction(
            name="ML:DB", confidence=0.8, channel="d", source_engine="ml"
        )
        self.assertEqual(defects_for_illumination([native, ml], "h"), [native])
        self.assertEqual(defects_for_illumination([native, ml], "d"), [native, ml])

    def test_persistent_worker_protocol_and_shutdown_without_ml_dependencies(self):
        script = self.root / "fake_worker.py"
        script.write_text(
            "import json,sys\nfor line in sys.stdin:\n request=json.loads(line)\n print('BV4CAM_ML_RESULT '+json.dumps({'result':{'status':'OK','defects':[],'paths':request['images']}}),flush=True)\n"
        )
        with (
            patch("app.engines.ml_process.resource_file", return_value=script),
            patch("app.engines.ml_process.data_directory", return_value=self.root),
        ):
            worker = MLWorker(sys.executable)
            try:
                pid = worker.process.pid
                for _ in range(2):
                    self.assertEqual(worker.inspect(self.paths, 5)["paths"], self.paths)
                    self.assertEqual(worker.process.pid, pid)
            finally:
                worker.close()
            self.assertIsNotNone(worker.process.poll())


if __name__ == "__main__":
    unittest.main()
