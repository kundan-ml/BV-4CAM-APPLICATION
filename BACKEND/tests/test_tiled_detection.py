import unittest
from pathlib import Path

import numpy as np

from app.engines.ml_config import parse_ml_configuration
from app.engines.tiled_detection import predict_tiles


class TiledDetectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "config/ml-inspection-tiled.ini"
        cls.config = parse_ml_configuration(path, path.read_bytes())

    def test_four_crops_merge_only_duplicate_classes_in_frame_coordinates(self):
        def predict(tiles, count):
            self.assertEqual(count, 4)
            self.assertEqual([tile.shape for tile in tiles], [(1120, 1344, 3)] * 4)
            return [
                [[1140, 100, 1190, 150, 0.9, 0]],
                [[36, 100, 86, 150, 0.8, 0], [36, 100, 86, 150, 0.7, 1]],
                [],
                [[70, 200, 120, 250, 0.6, 0]],
            ]

        boxes = predict_tiles(
            np.zeros((2048, 2448, 3), dtype=np.uint8), self.config, predict
        )
        self.assertEqual(
            boxes,
            [
                [1140, 100, 1190, 150, 0.9, 0],
                [1140, 100, 1190, 150, 0.7, 1],
                [1174, 1128, 1224, 1178, 0.6, 0],
            ],
        )

    def test_unsupported_frame_fails_before_inference(self):
        with self.assertRaisesRegex(ValueError, "cannot cover"):
            predict_tiles(np.zeros((400, 800, 3), dtype=np.uint8), self.config, None)
