"""Reserved YOLOv8 detection adapter. Deliberately not a simulated detector.

Replace this provider when validated weights, illumination selection, class
mapping and calibrated coordinate mapping are available. No ultralytics import
or weights download happens during backend startup.
"""

from collections.abc import Mapping


class YoloV8Engine:
    version = "yolov8-not-configured"

    def inspect_lens(self, images: Mapping[str, str]) -> dict[str, object]:
        raise NotImplementedError(
            "YOLOv8 inspection is reserved, not enabled. Supply a validated model "
            "adapter returning the existing status/defects/measurements contract."
        )
