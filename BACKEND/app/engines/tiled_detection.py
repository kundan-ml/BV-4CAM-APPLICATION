"""Four edge-anchored camera crops and class-wise merging in frame pixels."""

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from numpy import ndarray

    from app.engines.ml_config import MLConfig


def predict_tiles(
    image: "ndarray",
    config: "MLConfig",
    predict: Callable,
) -> list[list[float]]:
    import numpy as np

    height, width = image.shape[:2]
    th, tw = config.tile_height, config.tile_width
    if not (tw < width <= (2 - 0.15) * tw and th < height <= (2 - 0.15) * th):
        raise ValueError(
            f"Tiled detection cannot cover {width}×{height} with four {tw}×{th} "
            "tiles and at least 15% overlap"
        )

    offsets = [(x, y) for y in (0, height - th) for x in (0, width - tw)]
    tiles = [np.ascontiguousarray(image[y : y + th, x : x + tw]) for x, y in offsets]
    groups = predict(tiles, len(tiles))
    projected = []
    for (x, y), rows in zip(offsets, groups, strict=True):
        if not rows:
            continue
        boxes = np.asarray(rows, dtype=np.float64)
        if boxes.ndim != 2 or boxes.shape[1] != 6 or not np.isfinite(boxes).all():
            raise ValueError("ML returned invalid tile detections")
        boxes[:, :4] += (x, y, x, y)
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, width)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, height)
        if (boxes[:, 2:4] <= boxes[:, :2]).any():
            raise ValueError("ML returned an empty tile bounding box")
        projected.append(boxes)
    if not projected:
        return []

    boxes = np.concatenate(projected)
    order = np.argsort(-boxes[:, 4], kind="stable")
    areas = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
    keep = []
    while order.size:
        index = order[0]
        keep.append(index)
        order = order[1:]
        same = boxes[order, 5] == boxes[index, 5]
        candidates = order[same]
        intersection_size = (
            np.minimum(boxes[index, 2:4], boxes[candidates, 2:4])
            - np.maximum(boxes[index, :2], boxes[candidates, :2])
        ).clip(0)
        intersection = intersection_size.prod(axis=1)
        union = areas[index] + areas[candidates] - intersection
        same[same] = intersection > config.tile_merge_iou * union
        order = order[~same]
    return boxes[keep].tolist()
