"""Camera inventory, durable assignments and bounded previews, independent of ML."""

from collections import OrderedDict
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from app.hardware.contracts import CameraDriver, CameraError, CapturedImage
from app.hardware.pylon_camera import PylonCameraDriver
from app.models.hardware import (
    CameraAssignment,
    CameraParameters,
    HardwareConfig,
    HeadCapture,
    ImageFrame,
)
from app.persistence.files import replace_bytes

MAX_PREVIEW_BYTES = 96 * 1024 * 1024


class HardwareStation:
    """Owned exclusively by WorkLane.CAMERA; never concurrently call its driver."""

    def __init__(self, path: Path, driver: CameraDriver | None = None):
        self.path = path
        self.driver = driver if driver is not None else PylonCameraDriver()
        self.connected: dict[str, dict] = {}
        self.previews: OrderedDict[str, tuple[ImageFrame, CapturedImage]] = (
            OrderedDict()
        )
        self.sequence = 0

    def config(self) -> HardwareConfig:
        try:
            return HardwareConfig.model_validate_json(
                self.path.read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            return HardwareConfig()

    def snapshot(self) -> dict:
        config = self.config()
        return {
            "config": config.model_dump(),
            "connected": self.connected.copy(),
            "provider": "basler-pylon",
            "location": "local",
            "acquisition_mode": "test-snapshot",
            "peripheral_states": [
                {"id": item.id, "status": "adapter-required", "connected": False}
                for item in config.peripherals
            ],
        }

    def save(self, config: HardwareConfig) -> dict:
        if self.connected:
            raise CameraError("Disconnect cameras before changing hardware assignments")
        replace_bytes(self.path, config.model_dump_json(indent=2).encode("utf-8"))
        self.previews.clear()
        return self.snapshot()

    def assignment(self, camera_id):
        for item in self.config().cameras:
            if item.id == camera_id and item.enabled:
                return item
        raise CameraError(
            "Enabled camera assignment not found. Save its serial and illumination first."
        )

    def discover(self) -> list[dict]:
        return self.driver.discover()

    def connect(self, camera_id):
        camera = self.assignment(camera_id)
        status = self.driver.connect(camera.serial)
        self.connected[camera_id] = status
        return status

    def disconnect(self, camera_id):
        camera = self.assignment(camera_id)
        self.driver.disconnect(camera.serial)
        self.connected.pop(camera_id, None)
        self.previews.pop(camera_id, None)
        return {"connected": False, "serial": camera.serial}

    def configure(self, camera_id, parameters):
        camera = self.assignment(camera_id)
        try:
            status = self.driver.configure(
                camera.serial,
                parameters.exposure_us,
                parameters.gain,
                **parameters.model_dump(
                    exclude={"exposure_us", "gain"}, exclude_none=True
                ),
            )
        except Exception:
            self._refresh_connections([camera])
            raise
        self.connected[camera_id] = status
        return status

    def recipe_camera_plan(self, cameras):
        plan = []
        assignments = {
            (item.head, item.channel): item
            for item in self.config().cameras
            if item.enabled
        }
        for item in cameras:
            camera = assignments.get((item.head, item.channel))
            if camera is None or not self.connected.get(camera.id, {}).get("connected"):
                raise CameraError(
                    f"Connect the assigned camera for head {item.head}, channel {item.channel} before applying the recipe"
                )
            current = self.driver.status(camera.serial).get("parameters", {})
            previous = {}
            changes = {}
            for key, value in item.parameters.model_dump(exclude_none=True).items():
                node = current.get(key)
                if (
                    not node
                    or not node["writable"]
                    or not node["min"] <= value <= node["max"]
                ):
                    raise CameraError(
                        f"Head {item.head}, channel {item.channel}: {key} is unavailable, read-only, or outside the camera limits"
                    )
                step = node.get("step")
                if step and (value - node["min"]) % step:
                    raise CameraError(
                        f"Head {item.head}, channel {item.channel}: {key} does not match the camera increment"
                    )
                original = bool(node["value"]) if key == "reverse_x" else node["value"]
                if original != value:
                    previous[key] = original
                    changes[key] = value
            if changes:
                plan.append(
                    (
                        camera.id,
                        CameraParameters.model_validate(previous),
                        CameraParameters.model_validate(changes),
                    )
                )
        return plan

    def apply_recipe_cameras(self, plan):
        completed = []
        try:
            for camera_id, previous, changes in plan:
                status = self.configure(camera_id, changes)
                completed.append((camera_id, previous))
                actual = status.get("parameters", {})
                for key, expected in changes.model_dump(exclude_none=True).items():
                    readback = actual[key]["value"] if actual.get(key) else None
                    if readback is None or abs(readback - expected) > max(
                        1e-6, abs(expected) * 1e-6
                    ):
                        raise CameraError(
                            f"Camera {camera_id} {key}: requested {expected}, read back {readback}. Rolling back the changes."
                        )
        except Exception:
            self.restore_recipe_cameras(completed)
            raise
        return completed

    def restore_recipe_cameras(self, previous):
        errors = []
        for camera_id, values in reversed(previous):
            try:
                self.configure(camera_id, values)
            except Exception as error:
                errors.append(error)
        if errors:
            raise CameraError(
                "Camera rollback was incomplete. Check camera settings against the saved recipe rollback folder."
            ) from ExceptionGroup("Camera rollback", errors)

    def export_camera_pfs(self, camera_id: str):
        from app.hardware.pfs import identified_stream

        camera = self.assignment(camera_id)
        model, native = self.driver.export_pfs(camera.serial)
        return identified_stream(native, camera.serial, model)

    def camera_pfs(
        self, camera_id: str, data: bytes, apply: bool, expected: str | None
    ):
        import json
        from datetime import datetime, timezone
        from hashlib import sha256

        from app.hardware.pfs import identified_stream, imported_parameters
        from app.models.inspection_recipe import RecipeCamera

        camera = self.assignment(camera_id)
        model, native = self.driver.export_pfs(camera.serial)
        target, skipped = imported_parameters(data, camera.serial, model)
        current = self.driver.status(camera.serial).get("parameters", {})
        supported = {}
        for key, value in target.model_dump(exclude_none=True).items():
            feature = current.get(key)
            if feature and feature["writable"]:
                supported[key] = value
            else:
                skipped.append(key)
        if not supported:
            raise CameraError(
                "The PFS contains no writable supported parameters on this camera"
            )
        plan = self.recipe_camera_plan(
            [
                RecipeCamera(
                    head=camera.head,
                    channel=camera.channel,
                    parameters=CameraParameters.model_validate(supported),
                )
            ]
        )
        changes = {
            key: {"previous": previous.model_dump()[key], "requested": value}
            for _, previous, pending in plan
            for key, value in pending.model_dump(exclude_none=True).items()
        }
        preview_id = sha256(
            data + json.dumps(changes, sort_keys=True).encode()
        ).hexdigest()
        if apply and expected != preview_id:
            raise CameraError(
                "Camera settings changed or the PFS was not validated. Validate it again before applying."
            )
        report = {
            "preview_id": preview_id,
            "serial": camera.serial,
            "model": model,
            "changes": changes,
            "skipped_features": sorted(set(skipped)),
            "applied": False,
            "readback": {},
            "backup": None,
        }
        if apply and plan:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup = f"{camera.serial}-{stamp}-{uuid4().hex[:8]}.pfs"
            replace_bytes(
                self.path.parent / "camera-pfs-backups" / backup,
                identified_stream(native, camera.serial, model),
            )
            self.apply_recipe_cameras(plan)
            status = self.connected[camera_id]["parameters"]
            report.update(
                applied=True,
                readback={key: status[key]["value"] for key in changes},
                backup=backup,
            )
        return report

    def head_assignments(self, head: int) -> list[CameraAssignment]:
        cameras = [
            item for item in self.config().cameras if item.enabled and item.head == head
        ]
        if {item.channel for item in cameras} != {"h", "d", "n", "p"}:
            raise CameraError(
                "A head test requires four enabled assignments: h, d, n and p"
            )
        return sorted(
            cameras, key=lambda item: ("h", "d", "n", "p").index(item.channel)
        )

    def connect_head(self, head: int) -> dict:
        cameras = self.head_assignments(head)
        attempted = []
        try:
            for camera in sorted(cameras, key=lambda item: item.channel != "n"):
                if camera.id in self.connected:
                    self.connected[camera.id] = self.driver.status(camera.serial)
                else:
                    attempted.append(camera)
                    self.connect(camera.id)
        except Exception as error:
            cleanup_errors = []
            for camera in reversed(attempted):
                try:
                    self.disconnect(camera.id)
                except Exception as cleanup:
                    self.connected.setdefault(
                        camera.id, {"serial": camera.serial, "connected": False}
                    )
                    cleanup_errors.append(f"{camera.name}: {cleanup}")
            detail = (
                f"; disconnect failed: {'; '.join(cleanup_errors)}"
                if cleanup_errors
                else ""
            )
            raise CameraError(
                f"Head {head} connection failed: {error}{detail}"
            ) from error
        return self.snapshot()

    def connect_automatic_head(self) -> int:
        assignments = self.config().cameras
        for head in range(1, 5):
            channels = {
                item.channel
                for item in assignments
                if item.enabled and item.head == head
            }
            if channels == {"h", "d", "n", "p"}:
                self.connect_head(head)
                return head
        raise CameraError(
            "Save four enabled camera assignments for one head in Settings → Hardware"
        )

    def disconnect_head(self, head: int) -> dict:
        errors = []
        for camera in self.head_assignments(head):
            try:
                self.disconnect(camera.id)
            except Exception as error:
                errors.append(f"{camera.name}: {error}")
        if errors:
            raise CameraError(
                "Some cameras could not be released: " + "; ".join(errors)
            )
        return self.snapshot()

    def _refresh_connections(self, cameras: list[CameraAssignment]) -> None:
        for camera in cameras:
            try:
                self.connected[camera.id] = self.driver.status(camera.serial)
            except Exception:
                # Keep ownership visible so the operator can still disconnect.
                if camera.id in self.connected:
                    self.connected[camera.id]["connected"] = False

    def _frame_metadata(
        self, camera: CameraAssignment, image: CapturedImage
    ) -> ImageFrame:
        self.sequence += 1
        return ImageFrame(
            camera_id=camera.id,
            serial=camera.serial,
            channel=camera.channel,
            width=image.width,
            height=image.height,
            pixel_format=image.pixel_format,
            captured_at=image.captured_at,
            sequence=self.sequence,
        )

    def _publish_previews(self, frames: list[tuple[ImageFrame, CapturedImage]]) -> None:
        size = sum(len(image.png) for _, image in frames)
        if size > MAX_PREVIEW_BYTES:
            raise CameraError("Camera preview set exceeds the station memory limit")
        for metadata, _ in frames:
            self.previews.pop(metadata.camera_id, None)
        while (
            self.previews
            and sum(len(item[1].png) for item in self.previews.values()) + size
            > MAX_PREVIEW_BYTES
        ):
            self.previews.popitem(last=False)
        self.previews.update(
            (metadata.camera_id, (metadata, image)) for metadata, image in frames
        )

    def capture(self, camera_id, timeout_ms=3000) -> tuple[ImageFrame, CapturedImage]:
        self.previews.pop(camera_id, None)
        camera = self.assignment(camera_id)
        try:
            image = self.driver.capture(camera.serial, timeout_ms)
        except Exception:
            self._refresh_connections([camera])
            raise
        metadata = self._frame_metadata(camera, image)
        self._publish_previews([(metadata, image)])
        return metadata, image

    def capture_focus(self, head: int, camera_id: str | None, timeout_ms: int):
        if camera_id is not None:
            if self.assignment(camera_id).head != head:
                raise CameraError("The selected camera belongs to another head")
            return [self.capture(camera_id, timeout_ms)]
        capture, images = self.capture_head(head, timeout_ms)
        return list(zip(capture.frames, images, strict=True))

    def capture_head(
        self, head: int, timeout_ms: int = 3000, publish_preview: bool = True
    ) -> tuple[HeadCapture, list[CapturedImage]]:
        cameras = self.head_assignments(head)
        if publish_preview:
            for camera in cameras:
                self.previews.pop(camera.id, None)
        missing = [
            camera.name
            for camera in cameras
            if not self.connected.get(camera.id, {}).get("connected")
        ]
        if missing:
            raise CameraError(
                "Connect all head cameras before capture: " + ", ".join(missing)
            )
        started = perf_counter()
        master = next(camera.serial for camera in cameras if camera.channel == "n")
        followers = tuple(camera.serial for camera in cameras if camera.channel != "n")
        try:
            images = self.driver.capture_head(
                master, followers, timeout_ms, MAX_PREVIEW_BYTES
            )
        except Exception:
            self._refresh_connections(cameras)
            raise
        frames = [
            (self._frame_metadata(camera, images[camera.serial]), images[camera.serial])
            for camera in cameras
        ]
        if publish_preview:
            # Publish only the complete group, and reserve room for all four.
            self._publish_previews(frames)
        return HeadCapture(
            head=head,
            capture_id=uuid4().hex,
            acquisition_mode="diffuse-triggered-test-snapshot",
            capture_span_ms=round((perf_counter() - started) * 1000, 3),
            frames=[metadata for metadata, _ in frames],
        ), [image for _, image in frames]

    def preview(self, camera_id, sequence):
        item = self.previews.get(camera_id)
        if item is None or item[0].sequence != sequence:
            raise CameraError("Preview expired. Capture a new frame.")
        return item[1]

    def registration_preview(self, head, camera_id, sequence, reference_sequence):
        cameras = self.head_assignments(head)
        camera = next((item for item in cameras if item.id == camera_id), None)
        if camera is None:
            raise CameraError("The selected camera does not belong to this head.")
        image = self.preview(camera_id, sequence)
        reference = None
        if reference_sequence is not None and camera.channel != "h":
            telecentric = next(item for item in cameras if item.channel == "h")
            reference = self.preview(telecentric.id, reference_sequence)
        return camera, image, reference

    def close(self):
        self.driver.close()
        self.connected.clear()
        self.previews.clear()


_station: HardwareStation | None = None


def station() -> HardwareStation:
    global _station
    from app.core.config import settings

    path = settings.storage_path / "hardware.json"
    if _station is None:
        _station = HardwareStation(path)
    elif _station.path != path:
        _station.close()
        _station = HardwareStation(path)
    return _station


def close_hardware():
    if _station is not None:
        _station.close()


def hardware_summary() -> dict:
    """Last verified handle count, not a claim of PLC/production readiness."""
    return {
        "camera_connections": len(_station.connected) if _station else 0,
        "acquisition_mode": "commissioning",
        "production_trigger_ready": False,
    }
