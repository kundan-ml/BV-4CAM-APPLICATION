"""Epoch 54 INI, per-view thresholds and fault isolation."""

import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.engines.available_channels import available_configuration
from app.engines.ml_config import detection_ini_text, parse_ml_configuration
from app.engines.yolov8 import YoloV8Engine
from app.models.inspection import DefectPrediction
from app.recording.images import defects_for_illumination
from app.services import halcon_adapter

PROFILE = Path(__file__).resolve().parents[1] / "config/ml-inspection.example.ini"
CLASS_ORDER = (
    "AB BCE CE CS DB DC DE DL EG EHACM ET FE FL HS IB LNS LP LT MC MF PI RM SB SI SWC TM WS"
).split()


class Epoch54PairTests(unittest.TestCase):
    def setUp(self):
        self.config = parse_ml_configuration(PROFILE, PROFILE.read_bytes())
        self.engine = YoloV8Engine()
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = {key: str(temp / f"capture.{key}.bmp") for key in ("h", "p", "d")}
        for path in self.paths.values():
            Path(path).touch()
        self.model = Mock()
        self.enterContext(
            patch.object(self.engine, "_load_model", return_value=self.model)
        )
        self.enterContext(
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

    def row(self, code, score):
        return [1, 1, 20, 20, score, CLASS_ORDER.index(code)]

    def predict(self, first, fourth):
        self.model.predict.return_value = [
            SimpleNamespace(
                boxes=SimpleNamespace(
                    data=Mock(**{"cpu.return_value.tolist.return_value": rows})
                )
            )
            for rows in (first, fourth)
        ]
        return self.engine.inspect_local(self.paths, self.config)

    def test_all_54_thresholds_and_verdicts_round_trip(self):
        config = self.config
        self.assertEqual(config.class_order, CLASS_ORDER)
        self.assertEqual(config.pass_classes, ["AB", "CS", "DC", "FL", "TM"])
        self.assertEqual(
            {
                channel: len(row)
                for channel, row in config.illumination_thresholds.items()
            },
            {"h": 27, "p": 27},
        )
        self.assertEqual(config.threshold_for("h", "WS"), 0.5)
        self.assertEqual(config.threshold_for("p", "PI"), 0.00147247314453125)
        self.assertEqual(config.threshold_for("d", "EHACM"), 0.25)
        self.assertEqual(config.threshold_for("n", "HS"), 0.647)
        self.assertEqual(
            (config.confidence, config.iou, config.max_detections), (0.001, 0.70, 300)
        )
        self.assertEqual(
            parse_ml_configuration(PROFILE, detection_ini_text(config).encode()), config
        )

    def test_pair_status_and_independent_findings(self):
        db = self.row("DB", 0.4)
        ce = self.row("CE", 0.25)
        for first, fourth, expected, count in (
            ([db], [], "NOK", 1),
            ([], [db], "NOK", 1),
            ([db], [db], "NOK", 2),
            ([db], [ce], "NOK", 2),
            ([db, ce], [ce], "NOK", 3),
            ([], [], "OK", 0),
            ([self.row("AB", 0.5)], [], "OK", 1),
        ):
            with self.subTest(first=first, fourth=fourth):
                result = self.predict(first, fourth)
                self.assertEqual(result["status"], expected)
                self.assertEqual(len(result["defects"]), count)
                self.assertEqual(
                    result["measurements"]["ml_pair_matching"], "independent"
                )

    def test_a_finding_on_either_view_draws_on_both_without_a_second_detection(self):
        row = self.row("DB", 0.4)
        for source, first, fourth in (("h", [row], []), ("p", [], [row])):
            with self.subTest(source=source):
                raw = self.predict(first, fourth)
                self.assertEqual(len(raw["defects"]), 1)
                self.assertEqual(raw["channel_statuses"][source], "NOK")
                other = "p" if source == "h" else "h"
                self.assertEqual(raw["channel_statuses"][other], "OK")
                sample = SimpleNamespace(
                    images={
                        key: SimpleNamespace(absolute_path=path)
                        for key, path in self.paths.items()
                    }
                )
                with patch.object(
                    halcon_adapter, "inspect_frame_paths", return_value=raw
                ):
                    results = halcon_adapter.inspect_sample(sample)
                defects = [defect for view in results for defect in view.defects]
                self.assertEqual(len(defects), 1)
                self.assertIsInstance(defects[0], DefectPrediction)
                self.assertEqual(defects[0].channel, source)
                self.assertEqual(defects_for_illumination(defects, "h"), defects)
                self.assertEqual(defects_for_illumination(defects, "p"), defects)
                self.assertEqual(defects_for_illumination(defects, "d"), [])

    def test_no_detection_policy_applies_to_the_complete_pair(self):
        self.config.no_detection_status = "WARN"
        self.assertEqual(self.predict([], [])["status"], "WARN")
        self.assertEqual(self.predict([self.row("AB", 0.5)], [])["status"], "OK")
        self.assertEqual(self.predict([], [self.row("CE", 0.25)])["status"], "NOK")

    def test_boundary_uses_per_illumination_threshold_and_one_pair_call(self):
        first_threshold = self.config.threshold_for("h", "BCE")
        fourth_threshold = self.config.threshold_for("p", "BCE")
        result = self.predict(
            [
                self.row("BCE", math.nextafter(first_threshold, 0)),
                self.row("BCE", first_threshold),
            ],
            [self.row("BCE", first_threshold), self.row("BCE", fourth_threshold)],
        )
        self.assertEqual(
            [(d["channel"], d["applied_threshold"]) for d in result["defects"]],
            [("h", first_threshold), ("p", fourth_threshold)],
        )
        self.model.predict.assert_called_once()
        self.assertEqual(len(self.model.predict.call_args.kwargs["source"]), 2)
        candidate_floor = self.model.predict.call_args.kwargs["conf"]
        self.assertLess(candidate_floor, 0.001)
        self.assertAlmostEqual(candidate_floor, 0.001, places=9)
        result = self.predict(
            [], [self.row("FE", 0.001), self.row("FE", math.nextafter(0.001, 0))]
        )
        self.assertEqual([d["confidence"] for d in result["defects"]], [0.001])

    def test_missing_duplicate_and_gpu_fault_do_not_emit_a_verdict(self):
        with self.assertRaisesRegex(ValueError, "Incomplete detection pair"):
            self.engine.inspect_local({"h": self.paths["h"]}, self.config)
        with self.assertRaisesRegex(ValueError, "Incomplete detection pair"):
            available_configuration(self.config, {"p": self.paths["p"]})
        with self.assertRaisesRegex(ValueError, "same source"):
            self.engine.inspect_local(
                {"h": self.paths["h"], "p": self.paths["h"]}, self.config
            )
        self.model.predict.side_effect = RuntimeError("CUDA inference failed")
        with self.assertRaisesRegex(RuntimeError, "CUDA"):
            self.engine.inspect_local(self.paths, self.config)

    def test_frame_upload_rejects_cross_capture_or_wrong_illumination(self):
        with patch.object(
            halcon_adapter, "paired_detection_configuration", return_value=self.config
        ):
            halcon_adapter.validate_paired_frame_filenames(
                {"h": "LensA#1.tif", "p": "LensA#4.tif"}
            )
            with self.assertRaisesRegex(ValueError, "different capture identifiers"):
                halcon_adapter.validate_paired_frame_filenames(
                    {"h": "LensA#1.tif", "p": "LensB#4.tif"}
                )
            with self.assertRaisesRegex(ValueError, "must identify"):
                halcon_adapter.validate_paired_frame_filenames(
                    {"h": "LensA#1.tif", "p": "LensA#2.tif"}
                )
