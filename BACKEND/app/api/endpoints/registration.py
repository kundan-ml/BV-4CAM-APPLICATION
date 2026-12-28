"""Camera registration and setup-only alignment review."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi import Path as PathParameter

from app.api.dependencies import _manifest, _require, _require_setup, _sample
from app.api.endpoints.datasets import _network_request
from app.api.endpoints.hardware import call_camera, require_idle
from app.core.camera_operations import camera_inspection
from app.core.config import settings
from app.core.upload_workers import run_upload
from app.core.workers import WorkLane, run_worker
from app.models.datasets import LocalPathRequest
from app.models.registration import (
    CalibrationRequest,
    CameraCalibration,
    LiveRegistrationVerification,
    RegistrationChannel,
    RegistrationMethod,
    RegistrationResult,
    RegistrationRunRequest,
)
from app.services import registration_service
from app.services.catalog import get_image_record, save_manifest, scan_dataset
from app.services.dataset_uploads import import_folder
from app.services.local_folders import resolve_import_folder

router = APIRouter()
_active_heads: set[int] = set()
LiveHead = Annotated[int, PathParameter(ge=1, le=4)]


@contextmanager
def _calibration_job(head: int):
    if head in _active_heads:
        raise HTTPException(409, "Registration is already running for this head.")
    _active_heads.add(head)
    try:
        yield
    finally:
        _active_heads.discard(head)


@router.post("/registration/calibrate", response_model=CameraCalibration)
async def calibrate_registration(req: CalibrationRequest):
    _require("Operator")
    _require_setup()
    with _calibration_job(req.camera_head):
        manifest = _manifest(req.dataset_id)
        sample = _sample(manifest, req.sample_id)
        try:
            return await run_worker(
                WorkLane.ANALYSIS,
                registration_service.measure_registration,
                manifest,
                sample,
                req.camera_head,
                req.method,
            )
        except (OSError, ValueError) as error:
            raise HTTPException(422, str(error)) from error


def _open_grid_folder(path: str, network: bool):
    folder = resolve_import_folder(path, network_request=network)
    manifest = scan_dataset(
        folder,
        source_type="setup-upload",
        name=f"Registration · {folder.name}",
        persist=False,
    )
    sets = [
        {"id": sample.id, "name": sample.base_name}
        for sample in manifest.samples
        if {"h", "d", "n", "p"}.issubset(sample.images)
    ]
    if not sets:
        raise ValueError(
            "No complete four-illumination sets found. Choose a folder containing matching #1–#4 or .h/.d/.n/.p files."
        )
    save_manifest(manifest)
    return {"dataset_id": manifest.id, "sets": sets}


@router.post("/registration/source-folder")
async def registration_source_folder(
    request: Request,
    source: LocalPathRequest,
):
    _require("Operator")
    try:
        return await run_upload(
            _open_grid_folder, source.path, _network_request(request)
        )
    except PermissionError as error:
        raise HTTPException(403, str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(422, str(error)) from error


def _register_capture(frames, images, head, method):
    serials = {frame.channel: frame.serial for frame in frames}
    root = settings.storage_path / "uploads" / uuid4().hex[:12]
    manifest = import_folder(
        [
            (BytesIO(image.png), f"Grid.{frame.channel}.png")
            for frame, image in zip(frames, images, strict=True)
        ],
        root,
        lambda path: path,
        f"Registration · Camera Head {head}",
        "setup",
    )
    return registration_service.measure_registration(
        manifest, manifest.samples[0], head, method, serials
    )


async def _capture_for_analysis(head: int):
    clock = asyncio.get_running_loop().time
    deadline = clock() + 4
    while True:
        _require_setup()
        try:
            require_idle()
        except HTTPException:
            if clock() >= deadline:
                raise
            await asyncio.sleep(0.05)
            continue
        with camera_inspection():
            # The analysis owns its images and does not replace preview frames.
            return await call_camera("capture_head", head, 3000, False)


@router.post("/registration/calibrate-live/{head}", response_model=CameraCalibration)
async def calibrate_live_registration(
    head: LiveHead, method: RegistrationMethod = "optical"
):
    _require("Operator")
    _require_setup()
    with _calibration_job(head):
        # Contention is checked at capture time. The preview loop can continue
        # once this frozen image set is owned by the analysis worker.
        captured, images = await _capture_for_analysis(head)
        try:
            return await run_worker(
                WorkLane.ANALYSIS,
                _register_capture,
                captured.frames,
                images,
                head,
                method,
            )
        except (OSError, ValueError) as error:
            raise HTTPException(422, str(error)) from error


@router.post(
    "/registration/verify-live/{head}", response_model=LiveRegistrationVerification
)
async def verify_live_registration(head: LiveHead, run_id: str):
    from app.algorithms.registration.calibrate import verify_live_grid

    _require("Operator")
    _require_setup()
    with _calibration_job(head):
        try:
            calibration = registration_service.selected_calibration(head, run_id)
            capture, images = await _capture_for_analysis(head)
            serials = {frame.channel: frame.serial for frame in capture.frames}
            if calibration.camera_serials and calibration.camera_serials != serials:
                raise ValueError("Camera assignments changed. Recalibrate this head.")
            measurements = await run_worker(
                WorkLane.ANALYSIS,
                verify_live_grid,
                calibration,
                {
                    frame.channel: image.png
                    for frame, image in zip(capture.frames, images, strict=True)
                },
            )
            reference = next(frame for frame in capture.frames if frame.channel == "h")
            return LiveRegistrationVerification(
                run_id=run_id,
                captured_at=reference.captured_at,
                measurements=measurements,
            )
        except FileNotFoundError as error:
            raise HTTPException(404, str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(422, str(error)) from error


def _render(calibration, channel, image, reference, width):
    from app.algorithms.registration.review import render_review

    transform = next(row for row in calibration.channels if row.channel == channel)
    return render_review(
        image, calibration, transform, reference=reference, max_width=width
    )


@router.get("/registration/aligned/{head}/{channel}.png")
def aligned_registration(
    head: int, channel: RegistrationChannel, run_id: str, overlay: bool = False
):
    _require("Operator")
    try:
        calibration = registration_service.selected_calibration(head, run_id)
        source = Path(
            get_image_record(
                calibration.dataset_id, calibration.sample_id, channel
            ).absolute_path
        )
        reference = (
            Path(
                get_image_record(
                    calibration.dataset_id, calibration.sample_id, "h"
                ).absolute_path
            )
            if overlay and channel != "h"
            else None
        )
        image = _render(calibration, channel, source, reference, 1600)
    except FileNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    return Response(
        image, media_type="image/png", headers={"Cache-Control": "private, no-cache"}
    )


@router.get("/registration/live-preview/{head}/{camera_id}.png")
async def live_registration_preview(
    head: LiveHead,
    camera_id: str,
    run_id: str,
    sequence: int = Query(ge=1),
    reference_sequence: int | None = Query(default=None, ge=1),
):
    _require("Operator")
    _require_setup()
    try:
        calibration = registration_service.selected_calibration(head, run_id)
        camera, image, reference = await call_camera(
            "registration_preview", head, camera_id, sequence, reference_sequence
        )
        if (
            calibration.camera_serials
            and calibration.camera_serials.get(camera.channel) != camera.serial
        ):
            raise ValueError("The camera assignment changed. Recalibrate this head.")
        content = await run_worker(
            WorkLane.IO,
            _render,
            calibration,
            camera.channel,
            image.png,
            reference.png if reference else None,
            960,
        )
    except FileNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    except (ValueError, OSError) as error:
        raise HTTPException(422, str(error)) from error
    return Response(
        content, media_type="image/png", headers={"Cache-Control": "no-store"}
    )


@router.post("/registration/run", response_model=RegistrationResult)
async def registration_run(req: RegistrationRunRequest):
    _require_setup()
    _require("Operator")
    m = _manifest(req.dataset_id)
    s = _sample(m, req.sample_id)
    with _calibration_job(req.camera_head):
        return await run_worker(
            WorkLane.ANALYSIS,
            registration_service.run_registration,
            m,
            s,
            req.camera_head,
        )


@router.get("/registration/current")
def registration_current(camera_head: int | None = Query(default=None, ge=1, le=64)):
    _require("Operator")
    return registration_service.current(camera_head)


@router.post("/registration/save-outbox")
def registration_outbox(camera_head: int | None = Query(default=None, ge=1, le=64)):
    _require_setup()
    _require("Operator")
    try:
        return {"saved": str(registration_service.save_outbox(camera_head))}
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))


@router.post("/registration/direct-inbox")
def registration_inbox(
    camera_head: int | None = Query(default=None, ge=1, le=64),
    confirmed: bool = Query(default=False),
):
    _require_setup()
    _require("Service")
    if not confirmed:
        raise HTTPException(
            409,
            "Confirm direct Inbox replacement before continuing. The previous registration will be archived.",
        )
    try:
        return {
            "saved": str(registration_service.direct_inbox(camera_head)),
            "calibration_status": registration_service.current(camera_head).get(
                "calibration_status", "offline-estimate"
            ),
            "applied_to_inference": False,
        }
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc))
