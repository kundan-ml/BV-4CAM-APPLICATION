"""Decode once, then dispatch independent, replaceable measurement functions."""

from typing import BinaryIO

from PIL import Image

from app.algorithms.focus import brightness, contrast, sharpness


def image_metrics(path: str | BinaryIO) -> dict[str, float]:
    with Image.open(path) as source:
        gray = (
            source.convert("I").point(lambda value: value / 256).convert("L")
            if source.mode.startswith("I;16") or source.mode == "I"
            else source.convert("L")
        )
        gray.thumbnail((512, 512))
        return {
            "brightness": brightness.measure(gray),
            "contrast": contrast.measure(gray),
            "focus_score": sharpness.measure(gray),
        }
