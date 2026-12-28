"""Measure a four-illumination square grid against the telecentric reference."""

from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

from app.algorithms.registration.grid_calibration import (
    MODELS,
    extract,
    fit,
    matrix,
    metrics,
    parameters,
    project,
    split_indices,
)
from app.algorithms.registration.optical_calibration import optical_fit, optical_predict
from app.models.registration import (
    CalibrationChannel,
    CameraCalibration,
    RegistrationMethod,
    VerificationMeasurement,
)

CHANNELS = ("h", "d", "n", "p")


def read_grid_image(source: Path | bytes) -> np.ndarray:
    with Image.open(BytesIO(source) if isinstance(source, bytes) else source) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("Calibration images must be 12 megapixels or smaller.")
        if image.mode not in {"L", "I", "I;16", "I;16B", "F"}:
            raise ValueError("Use grayscale calibration images from the four cameras.")
        return np.asarray(image, dtype=np.float32)


def _fit_model(source, target, center, scale, method):
    train, validation, test = split_indices(source)
    development = np.r_[train, validation]
    optical = method == "optical"
    models = ("radial1", "radial2", "brown") if optical else MODELS

    def calculate(split, model):
        if optical:
            return optical_fit(source[split], target[split], center, scale, model)
        return fit(source[split], target[split], model, center, scale)

    def apply(coefficients, points):
        if optical:
            return (
                optical_predict(coefficients, (points - center) / scale) * scale
                + center
            )
        return project(coefficients, points)

    scores = {
        model: metrics(
            np.linalg.norm(
                apply(calculate(train, model), source[validation, 0])
                - target[validation, 0],
                axis=-1,
            )
        )["rmse"]
        for model in models
    }
    best = min(scores.values())
    model = next(
        name
        for name in models
        if scores[name] <= best + max(0.02 if optical else 0.03, 0.03 * best)
    )
    held_out = np.linalg.norm(
        apply(calculate(development, model), source[test]) - target[test], axis=-1
    )
    coefficients = calculate(np.arange(len(source)), model)
    fitted = np.linalg.norm(apply(coefficients, source[:, 0]) - target[:, 0], axis=-1)
    return model, coefficients, held_out, fitted


def _optical_correction(coefficients, moving, center, scale):
    def apply(points):
        return optical_predict(coefficients, (points - center) / scale) * scale + center

    # Reject a folded mapping on the measured grid footprint.
    x, y = np.meshgrid(
        *(
            np.linspace(lo, hi, 15)
            for lo, hi in zip(moving.min(axis=0), moving.max(axis=0))
        )
    )
    mesh = np.stack((x, y), axis=-1)
    jacobian = np.stack(
        [
            (apply(mesh + axis * 0.01) - apply(mesh - axis * 0.01)) / 0.02
            for axis in np.eye(2)
        ],
        axis=-1,
    )
    determinant = np.linalg.det(jacobian)
    if not np.all(np.isfinite(determinant) & (determinant > 0)):
        raise ValueError(
            "Optical mapping folds within the calibration area. Try Global."
        )
    local = np.eye(3)
    local[:2, :2] = np.column_stack(
        [
            (apply(center + axis * 0.01) - apply(center - axis * 0.01)) / 0.02
            for axis in np.eye(2)
        ]
    )
    local[:2, 2] = apply(center) - local[:2, :2] @ center
    return parameters(local, center)


def calibrate(
    paths: dict[str, Path], method: RegistrationMethod
) -> tuple[int, int, list[CalibrationChannel]]:
    if any(channel not in paths for channel in CHANNELS):
        raise ValueError(
            "Select one square-grid image for each of the four illuminations."
        )
    features = {}
    shape = None
    for channel in CHANNELS:
        pixels = read_grid_image(paths[channel])
        if shape is not None and pixels.shape != shape:
            raise ValueError(
                "All four calibration images must have the same pixel dimensions."
            )
        shape = pixels.shape
        try:
            features[channel] = extract(pixels)[0]
        except (ValueError, np.linalg.LinAlgError) as error:
            raise ValueError(f"{channel.upper()}: {error}") from error
    height, width = shape
    center = np.array([(width - 1) / 2, (height - 1) / 2])
    scale = max(shape) / 2
    reference = features["h"]
    rows = [
        CalibrationChannel(
            channel="h",
            model="reference",
            detected_boxes=len(reference),
            matched_boxes=len(reference),
            held_out_boxes=0,
            dx_px=0,
            dy_px=0,
            rotation_deg=0,
            scale_x=1,
            scale_y=1,
            matrix=np.eye(3).tolist(),
        )
    ]
    for channel in CHANNELS[1:]:
        candidates = features[channel]
        matches = sorted(
            reference.keys() & candidates.keys(), key=lambda key: (key[1], key[0])
        )
        if len(matches) < 25:
            raise ValueError(
                f"{channel.upper()}: fewer than 25 reliable matches against the telecentric grid."
            )
        moving = np.stack([candidates[key][0] for key in matches])
        fixed = np.stack([reference[key][0] for key in matches])
        optical = method == "optical"
        try:
            model, coefficients, held_out, fitted = _fit_model(
                moving, fixed, center, scale, method
            )
            if not all(
                np.isfinite(values).all() for values in (coefficients, held_out, fitted)
            ):
                raise ValueError("Registration returned non-finite residuals.")
            correction = (
                _optical_correction(coefficients, moving[:, 0], center, scale)
                if optical
                else parameters(coefficients, center)
            )
            transform = (
                matrix(coefficients[:8], "homography") if optical else coefficients
            )
        except (ValueError, np.linalg.LinAlgError) as error:
            raise ValueError(
                f"{channel.upper()} registration failed: {error}"
            ) from error
        center_errors = metrics(held_out[:, 0])
        rows.append(
            CalibrationChannel(
                channel=channel,
                model=model,
                detected_boxes=len(candidates),
                matched_boxes=len(matches),
                held_out_boxes=len(held_out),
                before_rmse_px=metrics(
                    np.linalg.norm(moving[:, 0] - fixed[:, 0], axis=-1)
                )["rmse"],
                held_out_rmse_px=center_errors["rmse"],
                held_out_p95_px=center_errors["p95"],
                held_out_max_px=center_errors["max"],
                held_out_edges_rmse_px=metrics(held_out[:, 1:])["rmse"],
                fitted_rmse_px=metrics(fitted)["rmse"],
                dx_px=correction["dx_px"],
                dy_px=correction["dy_px"],
                rotation_deg=correction["rotation_deg_clockwise"],
                scale_x=correction["scale_x"],
                scale_y=correction["scale_y"],
                matrix=transform.tolist(),
                optical_parameters=coefficients.tolist() if optical else [],
            )
        )
    return width, height, rows


def verify_live_grid(
    calibration: CameraCalibration, sources: dict[str, bytes]
) -> list[VerificationMeasurement]:
    """Measure the saved transform on a fresh capture without refitting it."""
    features = {}
    shape = calibration.height, calibration.width
    for channel in CHANNELS:
        pixels = read_grid_image(sources[channel])
        if pixels.shape != shape:
            raise ValueError("Live frame dimensions changed. Recalibrate this head.")
        try:
            features[channel] = extract(pixels)[0]
        except (ValueError, np.linalg.LinAlgError) as error:
            raise ValueError(f"{channel.upper()}: {error}") from error
    center = (np.array(shape[::-1]) - 1) / 2
    scale = max(shape) / 2
    reference = features["h"]
    verification = []
    for transform in calibration.channels:
        if transform.channel == "h":
            continue
        candidates = features[transform.channel]
        matches = sorted(reference.keys() & candidates.keys())
        if len(matches) < 25:
            raise ValueError(
                f"{transform.channel.upper()}: fewer than 25 matching live grid boxes."
            )
        moving = np.stack([candidates[key][0][0] for key in matches])
        fixed = np.stack([reference[key][0][0] for key in matches])
        if transform.optical_parameters:
            predicted = (
                optical_predict(
                    np.asarray(transform.optical_parameters), (moving - center) / scale
                )
                * scale
                + center
            )
        else:
            predicted = project(np.asarray(transform.matrix), moving)
        residual = np.linalg.norm(predicted - fixed, axis=-1)
        if not np.isfinite(residual).all():
            raise ValueError("Live verification returned non-finite residuals.")
        summary = metrics(residual)
        verification.append(
            VerificationMeasurement(
                channel=transform.channel,
                matched_boxes=len(matches),
                rmse_px=summary["rmse"],
                max_px=summary["max"],
            )
        )
    return verification
