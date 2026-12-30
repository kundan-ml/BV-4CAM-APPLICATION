"""Classification safety, model selection and portable configuration regressions."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core.config import settings
from app.engines.classification import ClassificationEngine
from app.engines.classification_config import ClassificationConfig, validate_classification_available
from app.models.auth import UserSession
from app.models.system import SystemSettings
from fastapi import HTTPException


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="classification-tests-")
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(settings, "storage_root", str(self.root)))
        self.stack.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        from app.api.endpoints import ml_settings as endpoint
        from app.api.endpoints import system
        from app.services import halcon_adapter, jobs, ml_settings, system_state

        self.adapter, self.jobs, self.state = halcon_adapter, jobs, system_state
        self.service, self.endpoint, self.system = ml_settings, endpoint, system
        self.stack.enter_context(
            patch.object(system_state, "SYSTEM_SETTINGS", SystemSettings())
        )
        self.stack.enter_context(patch.object(system_state, "MODE", "SETUP"))
        self.stack.enter_context(
            patch.object(
                system_state,
                "SESSION",
                UserSession(username="fixture", role="Administrator", logged_in=True),
            )
        )
        self.stack.enter_context(patch.object(jobs, "JOBS", {}))
        self.stack.enter_context(patch.object(jobs, "TASKS", {}))
        self.paths = {}
        for kind, filename in (
            ("detection", "ml-inspection.json"),
            ("classification", "classification-inspection.json"),
        ):
            config = json.loads(
                (Path(__file__).parents[1] / "config" / filename).read_text()
            )
            weights = self.root / (
                "trusted.pt" if kind == "detection" else "trusted.hdf5"
            )
            weights.write_bytes(b"fixture-not-real-weights")
            config.update(model_path=str(weights), python_executable=sys.executable)
            path = self.root / filename
            path.write_text(json.dumps(config))
            self.paths[kind] = path
        self.stack.enter_context(
            patch.object(
                ml_settings,
                "configuration_path",
                side_effect=lambda kind: self.paths[kind],
            )
        )
        self.config = ClassificationConfig.model_validate_json(
            self.paths["classification"].read_text()
        )

    def tearDown(self):
        self.stack.close()
        self.temp.cleanup()

    def test_reference_preprocessing_and_confirmed_h_channel(self):
        self.assertEqual(self.config.channels, ["h"])
        self.assertEqual(
            (self.config.image_height, self.config.image_width), (576, 672)
        )
        self.assertAlmostEqual(self.config.image_mean, 63.367997287092855)
        self.assertAlmostEqual(self.config.image_std_dev, 79.58048885600807)
        self.assertEqual(self.config.expected_output_classes, 12)
        self.assertTrue(self.config.class_mapping_confirmed)
        self.assertEqual(
            [i for i, item in enumerate(self.config.classes) if item.outcome == "OK"], [7]
        )
        self.assertEqual({item.code: item.threshold for item in self.config.classes},
                         {item.code: 0.90 if item.code == "NC" else 0.5 for item in self.config.classes})

    def test_unconfirmed_mapping_never_loads_or_infers(self):
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            ClassificationEngine()._load_model(
                self.config.model_copy(update={"class_mapping_confirmed": False})
            )
        with self.assertRaisesRegex(ValueError, "Confirmed class mapping"):
            ClassificationConfig.model_validate(
                {**self.config.model_dump(), "expected_output_classes": 10}
            )

    def test_threshold_selection_and_script_argmax_fallback(self):
        scores = [0.01] * len(self.config.classes)
        scores[1] = 0.8
        self.assertEqual(
            ClassificationEngine.select_prediction(scores, self.config), (1, 0.8, True)
        )
        scores[1] = 0.4
        self.assertEqual(
            ClassificationEngine.select_prediction(scores, self.config), (1, 0.4, False)
        )

    def test_invalid_probability_vectors_are_never_ok(self):
        for scores in ([0.1] * 10, [float("nan")] * 12, [-1] * 12, [2] * 12):
            with self.subTest(scores=scores), self.assertRaises(ValueError):
                ClassificationEngine.select_prediction(scores, self.config)

    def test_checkpoint_shape_must_match_exact_mapping(self):
        model = SimpleNamespace(
            input_shape=(None, 576, 672, 1), output_shape=(None, 10)
        )
        tf = SimpleNamespace(
            config=Mock(),
            keras=SimpleNamespace(
                models=SimpleNamespace(load_model=Mock(return_value=model))
            ),
            device=lambda _: nullcontext(),
        )
        tf.config.list_physical_devices.return_value = []
        with patch.dict(sys.modules, {"tensorflow": tf}):
            with self.assertRaisesRegex(ValueError, "shape mismatch"):
                ClassificationEngine()._load_model(self.config)

    def test_ml_selection_routes_classification_and_combined(self):
        self.state.SYSTEM_SETTINGS = SystemSettings(
            inspection_model_type="ml", ml_model_type="classification"
        )
        paths = {}
        for channel in ("h", "d", "n", "p"):
            path = self.root / f"{channel}.bmp"
            path.write_bytes(b"source")
            paths[channel] = str(path)
        result = {"status": "NOK", "defects": [], "engine": "tensorflow-classification"}
        fake = Mock()
        fake.inspect_lens.return_value = result
        with patch.object(self.adapter.engines, "get", return_value=fake) as get:
            self.assertEqual(self.adapter.inspect_frame_paths(paths), result)
        get.assert_called_once_with("classification")
        from app.engines.combined import CombinedEngine

        with patch("app.engines.combined.engines.get", return_value=fake) as get:
            combined = CombinedEngine().inspect_lens(paths)
        self.assertCountEqual(
            [call.args[0] for call in get.call_args_list], ["halcon", "classification"]
        )
        self.assertEqual(combined["status"], "NOK")

    def test_model_profile_persists_and_rejects_stale_revision(self):
        current = self.service.read_configuration("classification")
        current.config.classes[0].threshold = 0.7
        with patch.object(self.endpoint.engines, "close") as close:
            saved = self.endpoint.save_model_configuration(current)
        self.assertEqual(saved.config.classes[0].threshold, 0.7)
        close.assert_called_once()
        with self.assertRaises(HTTPException) as failure:
            self.endpoint.save_model_configuration(current)
        self.assertEqual(failure.exception.status_code, 409)
        self.assertEqual(
            self.service.read_configuration("classification").revision, saved.revision
        )

    def test_frozen_model_profile_keeps_its_illumination_and_requires_mapping(self):
        current = self.service.read_configuration("classification")
        weights = self.root / "classifier.hdf5.pb"
        weights.touch()
        current.config.model_path = str(weights)
        current.config.class_mapping_confirmed = False
        with patch.object(self.endpoint.engines, "close"):
            saved = self.endpoint.save_model_configuration(current)
        self.assertTrue(saved.config.weights_path().samefile(weights))
        self.assertEqual(saved.config.channels, ["h"])
        with self.assertRaisesRegex(ValueError, "mapping is not confirmed"):
            validate_classification_available(saved.config)

    def test_model_profile_permissions_and_active_job_guard(self):
        current = self.service.read_configuration("classification")
        self.state.MODE = "AUTO"
        with self.assertRaises(HTTPException) as failure:
            self.endpoint.save_model_configuration(current)
        self.assertEqual(failure.exception.status_code, 409)
        self.state.MODE = "SETUP"
        self.state.SESSION.role = "Operator"
        with self.assertRaises(HTTPException) as failure:
            self.endpoint.save_model_configuration(current)
        self.assertEqual(failure.exception.status_code, 403)
        self.state.SESSION.role = "Administrator"
        self.jobs.JOBS["busy"] = SimpleNamespace(status="running")
        with self.assertRaises(HTTPException) as failure:
            self.endpoint.save_model_configuration(current)
        self.assertEqual(failure.exception.status_code, 409)

    def test_profile_route_rejects_url_payload_mismatch(self):
        current = self.service.read_configuration("classification")
        with self.assertRaises(HTTPException) as failure:
            asyncio.run(self.endpoint.put_model_configuration("detection", current))
        self.assertEqual(failure.exception.status_code, 422)

    def test_selected_model_is_saved_with_complete_machine_settings(self):
        request = SystemSettings(
            inspection_model_type="ml", ml_model_type="classification"
        )
        with patch.object(self.system, "validate_ml_available") as validate:
            self.system.put_settings(request)
        validate.assert_called_once_with("classification")
        self.assertEqual(
            json.loads((self.root / "system_settings.json").read_text())[
                "ml_model_type"
            ],
            "classification",
        )

    def test_classification_has_no_fabricated_geometry_contract(self):
        from app.models.inspection import DefectPrediction
        from app.recording.images import defects_for_illumination

        result = DefectPrediction(
            name="Classification:Dark Edge",
            confidence=0.9,
            channel="h",
            source_engine="ml",
        )
        self.assertIsNone(result.bbox_xywh_norm)
        self.assertIsNone(result.polygon_norm)
        self.assertEqual(defects_for_illumination([result], "d"), [])
        self.assertEqual(defects_for_illumination([result], "h"), [result])
