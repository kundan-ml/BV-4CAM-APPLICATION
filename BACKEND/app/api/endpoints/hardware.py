"""Offline hardware commissioning, separate from production PLC actuation."""

import uuid

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi import Path as PathParameter

from app.api.dependencies import _require, _require_setup
from app.core.camera_operations import camera_inspection, camera_inspection_active
from app.core.config import settings
from app.core.workers import WorkLane, run_worker
from app.engines.selection import selected_ml_engine
from app.hardware.profiles import commissioning_profiles
from app.hardware.pylon_camera import CameraError
from app.hardware.station import station
from app.models.hardware import (
    CameraInspectionRequest,
    CameraParameters,
    CaptureRequest,
    HardwareConfig,
    HeadInspectionRequest,
)
from app.models.inspection import SampleInspection
from app.services import camera_inspection as captures
from app.services import storage_service
from app.services import system_state as state
from app.services.frame_inspection import (
    frame_transaction,
    run_frame_step,
    run_recording_step,
)
from app.services.halcon_adapter import inspect_sample
from app.services.jobs import (
    JOBS,
    TASKS,
    check_job_admission,
    compact_completed_jobs,
    manual_baseline,
    publish_single_inspection,
)

router = APIRouter(prefix="/hardware", tags=["Hardware commissioning"])


def require_idle():
    if (
        camera_inspection_active()
        or any(job.status in {"queued", "running"} for job in JOBS.values())
        or any(not task.done() for task in TASKS.values())
    ):
        raise HTTPException(
            409, "Wait for inspection to finish before testing or changing hardware"
        )


async def call_camera(method, *args):
    try:
        return await run_worker(
            WorkLane.CAMERA, lambda: getattr(station(), method)(*args)
        )
    except (CameraError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    except Exception as error:
        state.add_log("error", f"Camera {method} failed: {error}")
        raise HTTPException(503, f"Camera operation failed: {error}") from error


@router.get("")
async def hardware_inventory():
    _require("Service")
    return await call_camera("snapshot")


@router.put("", response_model=None)
async def save_hardware(req: HardwareConfig):
    _require("Service")
    _require_setup()
    require_idle()
    result = await call_camera("save", req)
    state.add_log(
        "info", f"Hardware assignments saved by {state.current_session().username}"
    )
    return result


@router.post("/discover")
async def discover_cameras():
    _require("Service")
    _require_setup()
    require_idle()
    return {"devices": await call_camera("discover")}


@router.get("/profiles")
async def hardware_profiles():
    _require("Service")
    return {"profiles": commissioning_profiles()}


@router.post("/heads/{head}/connect")
async def connect_head(head: int = PathParameter(ge=1, le=4)):
    _require("Service")
    _require_setup()
    require_idle()
    result = await call_camera("connect_head", head)
    state.add_log(
        "info", f"Head {head}: four cameras connected for sequential test snapshots"
    )
    return result


@router.post("/heads/{head}/disconnect")
async def disconnect_head(head: int = PathParameter(ge=1, le=4)):
    _require("Service")
    _require_setup()
    require_idle()
    result = await call_camera("disconnect_head", head)
    state.add_log("info", f"Head {head}: cameras released")
    return result


@router.post("/heads/{head}/capture")
async def capture_head(req: CaptureRequest, head: int = PathParameter(ge=1, le=4)):
    _require("Operator")
    _require_setup()
    require_idle()
    metadata, _ = await call_camera("capture_head", head, req.timeout_ms)
    return metadata


@router.post("/cameras/{camera_id}/connect")
async def connect_camera(camera_id: str):
    _require("Service")
    _require_setup()
    require_idle()
    result = await call_camera("connect", camera_id)
    state.add_log(
        "info", f"Camera {result['serial']} connected for local test acquisition"
    )
    return result


@router.post("/cameras/{camera_id}/disconnect")
async def disconnect_camera(camera_id: str):
    _require("Service")
    _require_setup()
    require_idle()
    result = await call_camera("disconnect", camera_id)
    state.add_log("info", f"Camera {result['serial']} disconnected")
    return result


@router.put("/cameras/{camera_id}/parameters")
async def camera_parameters(camera_id: str, req: CameraParameters):
    _require("Service")
    _require_setup()
    require_idle()
    return await call_camera("configure", camera_id, req)


@router.post("/cameras/{camera_id}/capture")
async def capture_camera(camera_id: str, req: CaptureRequest):
    _require("Operator")
    _require_setup()
    require_idle()
    metadata, _ = await call_camera("capture", camera_id, req.timeout_ms)
    return metadata


@router.get("/cameras/{camera_id}/preview")
async def camera_preview(camera_id: str, sequence: int = Query(ge=1)):
    _require("Operator")
    image = await call_camera("preview", camera_id, sequence)
    return Response(
        image.png,
        media_type="image/png",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/cameras/{camera_id}/inspect", response_model=SampleInspection)
async def inspect_camera(camera_id: str, req: CameraInspectionRequest):
    return await _inspect_capture(req, camera_id=camera_id)


@router.post("/heads/{head}/inspect", response_model=SampleInspection)
async def inspect_head(
    req: HeadInspectionRequest, head: int = PathParameter(ge=1, le=4)
):
    return await _inspect_capture(req, head=head)


async def _inspect_capture(
    req: CameraInspectionRequest,
    *,
    camera_id: str | None = None,
    head: int | None = None,
) -> SampleInspection:
    _require("Operator")
    _require_setup()
    require_idle()
    check_job_admission()
    with camera_inspection():
        async with frame_transaction():
            group = None
            if head is None:
                metadata, image = await call_camera(
                    "capture", camera_id, req.timeout_ms
                )
                assignment = await call_camera("assignment", camera_id)
                head = assignment.head
                frames = [(metadata, image)]
            else:
                group, images = await call_camera("capture_head", head, req.timeout_ms)
                frames = list(zip(group.frames, images, strict=True))
            engine = selected_ml_engine() if req.engine == "ml" else None
            frame_id = uuid.uuid4().hex[:12]
            root = settings.storage_path / "uploads" / frame_id
            sources = [
                (
                    metadata,
                    image,
                    root / f"Camera{metadata.serial}_{frame_id}.{metadata.channel}.png",
                )
                for metadata, image in frames
            ]
            keep_source = False
            try:
                manifest, sample = await run_frame_step(
                    captures.prepare_capture_set, sources, head
                )
                rows = await run_frame_step(
                    inspect_sample,
                    sample,
                    engine_name=engine,
                    allow_partial=group is None,
                )
                by_channel = {metadata.channel: metadata for metadata, _ in frames}
                for row in rows:
                    metadata = by_channel[row.channel]
                    row.measurements["width_px"] = metadata.width
                    row.measurements["height_px"] = metadata.height
                    row.measurements["camera_serial"] = metadata.serial
                    row.measurements["captured_at"] = metadata.captured_at
                    if group is not None:
                        row.measurements.update(
                            capture_group=group.capture_id,
                            capture_span_ms=group.capture_span_ms,
                            acquisition_mode=group.acquisition_mode,
                            inspection_scope="four-illumination-test",
                        )
                result = captures.inspection_result(manifest, sample, rows)
                baseline = await manual_baseline(manifest)
                # Accepted durable writes can finish after cancellation. Once
                # they begin, never remove a source possibly referenced by them.
                keep_source = True
                await run_frame_step(
                    captures.commit_capture, manifest, sample, result, head
                )
                await run_recording_step(
                    storage_service.enqueue_store, manifest, sample, result
                )
                publish_single_inspection(manifest, result, baseline)
            except HTTPException:
                raise
            except Exception as error:
                state.add_log("error", f"Camera inspection failed: {error}")
                if isinstance(error, ValueError):
                    raise HTTPException(422, str(error)) from error
                raise HTTPException(
                    503, f"Camera inspection failed: {error}"
                ) from error
            finally:
                if not keep_source:
                    # The request owns these private filenames even if cancelled
                    # while its accepted IO step is finishing on another thread.
                    for _, _, path in sources:
                        await run_worker(WorkLane.IO, path.unlink, missing_ok=True)
            state.add_log(
                "info",
                f"Head {head} · {','.join(by_channel)} · P{result.position} · {result.status} · "
                + (
                    "sequential four-camera test"
                    if group
                    else "available-illumination test"
                ),
            )
    await compact_completed_jobs()
    return result
