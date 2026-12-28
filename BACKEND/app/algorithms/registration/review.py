"""Resample review images without modifying inspection inputs."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates

from app.algorithms.registration.grid_calibration import project
from app.algorithms.registration.optical_calibration import distort
from app.models.registration import CalibrationChannel, CameraCalibration


def _image(source: Path | bytes) -> Image.Image:
    stream = BytesIO(source) if isinstance(source, bytes) else source
    with Image.open(stream) as image:
        if image.mode in {"I", "I;16", "I;16B", "F"}:
            values = np.asarray(image, dtype=np.float32)
            maximum = max(1.0, float(np.percentile(values, 99.5)))
            return Image.fromarray(
                np.uint8(np.clip(values * (255.0 / maximum), 0, 255))
            )
        return image.convert("L")


@lru_cache(maxsize=6)
def _inverse_grid(width, height, output_width, output_height, matrix, optical):
    inverse = np.linalg.inv(np.asarray(matrix).reshape(3, 3))
    center = np.array([(width - 1) / 2, (height - 1) / 2])
    scale = max(width, height) / 2
    coordinates = np.empty((2, output_height, output_width), dtype=np.float32)
    for y in range(0, output_height, 96):
        yy, xx = np.mgrid[y : min(y + 96, output_height), :output_width]
        pixels = np.stack(
            (
                (xx + 0.5) * width / output_width - 0.5,
                (yy + 0.5) * height / output_height - 0.5,
            ),
            axis=-1,
        )
        if optical:
            reference = (pixels - center) / scale
            trial = reference.copy()
            for _ in range(60):
                step = reference - distort(trial, optical)
                trial += step
                if np.max(np.abs(step)) * scale < 0.0001:
                    break
            mapped = project(inverse, trial) * scale + center
            valid = (
                np.linalg.norm(distort(trial, optical) - reference, axis=-1) * scale
                < 0.01
            )
        else:
            mapped = project(inverse, pixels)
            valid = np.ones(xx.shape, dtype=bool)
        mapped[~(valid & np.isfinite(mapped).all(axis=-1))] = -1
        coordinates[:, y : y + len(yy)] = mapped[..., ::-1].transpose(2, 0, 1)
    coordinates.flags.writeable = False
    return coordinates


def render_review(
    source: Path | bytes,
    calibration: CameraCalibration,
    transform: CalibrationChannel,
    *,
    reference: Path | bytes | None = None,
    max_width: int = 1600,
) -> bytes:
    image = _image(source)
    width, height = calibration.width, calibration.height
    if image.size != (width, height):
        raise ValueError(
            f"Frame dimensions must match the saved calibration ({width} × {height})."
        )
    size = (
        min(max_width, width),
        max(1, round(min(max_width, width) * height / width)),
    )
    if transform.channel == "h":
        preview = image.resize(size, Image.Resampling.BILINEAR)
    else:
        coordinates = _inverse_grid(
            width,
            height,
            *size,
            tuple(value for row in transform.matrix for value in row),
            tuple(transform.optical_parameters),
        )
        preview = Image.fromarray(
            map_coordinates(
                np.asarray(image),
                coordinates,
                order=1,
                mode="constant",
                cval=0,
                prefilter=False,
            )
        )
    if reference is not None and transform.channel != "h":
        reference_image = _image(reference)
        if reference_image.size != image.size:
            raise ValueError("The comparison reference has a different frame size.")
        red = reference_image.resize(size, Image.Resampling.BILINEAR)
        preview = Image.merge("RGB", (red, preview, preview))
    output = BytesIO()
    preview.save(output, "PNG", compress_level=1)
    return output.getvalue()
