"""Local Basler pylon adapter. All access belongs to the camera worker lane."""

from contextlib import ExitStack
from datetime import datetime, timezone
from io import BytesIO
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PIL import Image

from app.hardware.contracts import CameraError as CameraError
from app.hardware.contracts import CapturedImage as CapturedImage

MAX_FRAME_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 32_000_000
CAMERA_FEATURES = {
    "exposure_us": ("ExposureTime", "ExposureTimeAbs"),
    "gain": ("Gain", "GainRaw"),
    "black_level": ("BlackLevel", "BlackLevelRaw"),
    "width": ("Width",),
    "height": ("Height",),
    "offset_x": ("OffsetX",),
    "offset_y": ("OffsetY",),
    "line_debouncer_time_us": ("LineDebouncerTime", "LineDebouncerTimeAbs"),
    "reverse_x": ("ReverseX",),
}


class PylonCameraDriver:
    """Persistent handles and scoped acquisition settings for station snapshots."""

    def __init__(self):
        self._pylon = None
        self._genicam = None
        self._cameras = {}
        self._failed_sessions: set[str] = set()

    def _sdk(self):
        if self._pylon is None:
            try:
                from pypylon import genicam, pylon
            except (ImportError, OSError) as error:
                raise CameraError(
                    "Basler SDK unavailable. Install pylon and requirements-hardware.txt "
                    "on this camera PC, then restart the application."
                ) from error
            self._pylon, self._genicam = pylon, genicam
        return self._pylon

    def discover(self) -> list[dict]:
        factory = self._sdk().TlFactory.GetInstance()
        found = []
        for info in factory.EnumerateDevices():

            def value(name):
                method = getattr(info, name, None)
                try:
                    return str(method()) if method else ""
                except Exception:
                    return ""

            found.append(
                {
                    "serial": value("GetSerialNumber"),
                    "model": value("GetModelName"),
                    "name": value("GetUserDefinedName") or value("GetFriendlyName"),
                    "transport": value("GetDeviceClass"),
                    "ip": value("GetIpAddress"),
                    "mac": value("GetMacAddress"),
                }
            )
        return found

    def export_pfs(self, serial: str) -> tuple[str, bytes]:
        camera = self._camera(serial)
        if camera.IsGrabbing():
            raise CameraError("Stop acquisition before saving camera features")
        with TemporaryDirectory(prefix="bv4cam-pfs-") as directory:
            path = Path(directory) / "camera.pfs"
            self._sdk().FeaturePersistence.Save(str(path), camera.GetNodeMap())
            if path.stat().st_size > 512 * 1024:
                raise CameraError("The SDK feature stream exceeds the backup limit")
            return str(camera.GetDeviceInfo().GetModelName()), path.read_bytes()

    def _camera(self, serial):
        if serial in self._failed_sessions:
            raise CameraError(
                "Previous camera cleanup failed. Disconnect it or restart the application before retrying."
            )
        camera = self._cameras.get(serial)
        if camera is None or not camera.IsOpen():
            raise CameraError("Camera is not connected. Connect it before capturing.")
        return camera

    def _node(self, camera, names):
        for name in names:
            try:
                node = camera.GetNodeMap().GetNode(name)
                if self._genicam.IsReadable(node):
                    return node
            except Exception:
                continue
        return None

    def _parameter(self, node):
        if node is None:
            return None
        value = node.GetValue()
        boolean = isinstance(value, bool)
        increment = 1 if boolean else node.GetInc() if isinstance(value, int) else None
        return {
            "value": float(value),
            "min": 0 if boolean else float(node.GetMin()),
            "max": 1 if boolean else float(node.GetMax()),
            "step": increment,
            "writable": bool(self._genicam.IsWritable(node)),
        }

    def _parameter_node(self, session, serial, key):
        camera = self._camera(serial)
        node = self._node(camera, CAMERA_FEATURES[key])
        if key == "line_debouncer_time_us":
            selector = self._node(camera, ("LineSelector",))
            if selector is not None and selector.GetValue() != "Line1":
                if not self._genicam.IsWritable(selector):
                    return None
                try:
                    self._temporary_feature(session, serial, "LineSelector", "Line1")
                except Exception:
                    return None
                node = self._node(camera, CAMERA_FEATURES[key])
        return node

    def status(self, serial: str) -> dict:
        camera = self._camera(serial)
        parameters = {}
        for key in CAMERA_FEATURES:
            with ExitStack() as session:
                parameters[key] = self._parameter(
                    self._parameter_node(session, serial, key)
                )
        return {
            "serial": serial,
            "connected": True,
            "exposure_us": parameters["exposure_us"],
            "gain": parameters["gain"],
            "parameters": parameters,
            "width": int(camera.Width.GetValue()),
            "height": int(camera.Height.GetValue()),
        }

    def connect(self, serial: str) -> dict:
        if serial in self._cameras:
            return self.status(serial)
        if len(self._cameras) >= 16:
            raise CameraError("Maximum 16 camera connections per station")
        sdk = self._sdk()
        factory = sdk.TlFactory.GetInstance()
        info = next(
            (
                item
                for item in factory.EnumerateDevices()
                if item.GetSerialNumber() == serial
            ),
            None,
        )
        if info is None:
            raise CameraError(f"Camera {serial} was not discovered on this PC")
        camera = sdk.InstantCamera(factory.CreateDevice(info))
        try:
            # Drop pylon's default configurator, which disables existing triggers on Open.
            camera.RegisterConfiguration(
                None, sdk.RegistrationMode_ReplaceAll, sdk.Cleanup_None
            )
            camera.Open()
            camera.MaxNumBuffer.SetValue(2)
            # Keep the camera's persisted ROI/pixel format. Never silently rewrite
            # quality-relevant sensor/illumination settings when merely connecting.
            self._cameras[serial] = camera
            return self.status(serial)
        except Exception as error:
            # Retain ownership if the SDK cannot close a partly opened handle.
            self._cameras[serial] = camera
            self._failed_sessions.add(serial)
            try:
                self.disconnect(serial)
            except Exception as cleanup:
                raise CameraError(
                    "Camera initialization and cleanup failed. Restart the application and verify trigger settings before reconnecting."
                ) from ExceptionGroup("Camera startup failed", [error, cleanup])
            raise

    def configure(
        self, serial: str, exposure_us: float | None, gain: float | None, **parameters
    ) -> dict:
        with ExitStack() as session:
            self._apply_parameters(
                session,
                serial,
                {"exposure_us": exposure_us, "gain": gain, **parameters},
            )
        return self.status(serial)

    def _apply_parameters(self, session, serial, parameters):
        changes = []
        for key, value in parameters.items():
            if value is None:
                continue
            names = CAMERA_FEATURES[key]
            node = self._parameter_node(session, serial, key)
            if node is None or not self._genicam.IsWritable(node):
                raise CameraError(
                    f"{names[0]} is unavailable or read-only on this camera"
                )
            previous = node.GetValue()
            if isinstance(previous, bool):
                changes.append((1, node, previous, bool(value)))
                continue
            if not isfinite(value) or not node.GetMin() <= value <= node.GetMax():
                raise CameraError(
                    f"{names[0]} must be between {node.GetMin()} and {node.GetMax()}"
                )
            # Validate every field before the first hardware write.
            if isinstance(previous, int):
                if value != int(value):
                    raise CameraError(f"{names[0]} requires a whole number")
                increment = int(node.GetInc())
                if increment > 0 and (int(value) - int(node.GetMin())) % increment:
                    raise CameraError(f"{names[0]} requires increments of {increment}")
            # Shrink ROI dimensions before moving offsets; move offsets before
            # expansion. Reverse ordering also restores the original geometry.
            priority = (
                (0 if value < previous else 2) if key in {"width", "height"} else 1
            )
            changes.append((priority, node, previous, type(previous)(value)))
        applied = []
        try:
            for _, node, previous, value in sorted(
                changes, key=lambda change: change[0]
            ):
                applied.append((node, previous))
                node.SetValue(value)
        except Exception as error:
            rollback_failed = False
            for node, previous in reversed(applied):
                try:
                    node.SetValue(previous)
                except Exception:
                    rollback_failed = True
            if rollback_failed:
                self.disconnect(serial)
                raise CameraError(
                    "Camera parameter update failed; rollback incomplete. Camera disconnected; verify settings before reconnecting."
                ) from error
            raise CameraError(f"Camera rejected parameter update: {error}") from error

    def _feature(self, serial, name):
        node = self._node(self._camera(serial), (name,))
        if node is None:
            raise CameraError(f"Camera {serial} lacks readable {name}")
        return node

    def _restore_feature(self, serial, name, node, previous):
        try:
            node.SetValue(previous)
        except Exception as error:
            self._failed_sessions.add(serial)
            raise CameraError(f"Camera {serial} could not restore {name}") from error

    def _temporary_feature(self, session, serial, name, value):
        node = self._feature(serial, name)
        previous = node.GetValue()
        if previous != value:
            if not self._genicam.IsWritable(node):
                raise CameraError(f"Camera {serial} {name} is read-only")
            session.callback(self._restore_feature, serial, name, node, previous)
            node.SetValue(value)

    def _configure_capture(self, session, serial, *, mode="Continuous", follower=False):
        self._temporary_feature(session, serial, "AcquisitionMode", mode)
        selector = self._feature(serial, "TriggerSelector")
        # Disable any saved burst/exposure triggers during this snapshot only.
        for entry in selector.GetEntries():
            if self._genicam.IsAvailable(entry) and entry.GetSymbolic() != "FrameStart":
                self._temporary_feature(
                    session, serial, "TriggerSelector", entry.GetSymbolic()
                )
                self._temporary_feature(session, serial, "TriggerMode", "Off")
        self._temporary_feature(session, serial, "TriggerSelector", "FrameStart")
        self._temporary_feature(session, serial, "TriggerMode", "Off")
        if follower:
            self._temporary_feature(session, serial, "TriggerSource", "Line1")
            self._temporary_feature(session, serial, "TriggerActivation", "RisingEdge")
            self._temporary_feature(session, serial, "TriggerMode", "On")

    def _stop_grab(self, serial, camera):
        try:
            if camera.IsGrabbing():
                camera.StopGrabbing()
        except Exception as error:
            self._failed_sessions.add(serial)
            raise CameraError(f"Camera {serial} could not stop acquisition") from error

    def _encode(self, camera, result, captured_at) -> CapturedImage:
        width, height = int(result.GetWidth()), int(result.GetHeight())
        if width < 1 or height < 1 or width * height > MAX_PIXELS:
            raise CameraError("Camera frame exceeds the 32 megapixel station limit")
        pixel_format = str(camera.PixelFormat.GetValue())
        if pixel_format in {"Mono8", "Mono16"}:
            array = result.Array.copy()
        else:
            converter = self._sdk().ImageFormatConverter()
            mono = pixel_format.startswith("Mono")
            converter.OutputPixelFormat = (
                self._sdk().PixelType_Mono16
                if mono
                else self._sdk().PixelType_RGB8packed
            )
            converter.OutputBitAlignment = (
                self._sdk().OutputBitAlignment_LsbAligned
                if mono
                else self._sdk().OutputBitAlignment_MsbAligned
            )
            array = converter.Convert(result).GetArray().copy()
        output = BytesIO()
        Image.fromarray(array).save(output, format="PNG", compress_level=1)
        png = output.getvalue()
        if len(png) > MAX_FRAME_BYTES:
            raise CameraError("Encoded camera frame exceeds 64 MiB")
        return CapturedImage(png, width, height, pixel_format, captured_at)

    def _check_result(self, result):
        if not result.GrabSucceeded():
            raise CameraError(f"Capture failed: {result.GetErrorDescription()}")
        return datetime.now(timezone.utc).isoformat()

    def capture(self, serial: str, timeout_ms: int = 3000) -> CapturedImage:
        camera = self._camera(serial)
        if not 100 <= timeout_ms <= 10000:
            raise CameraError("Capture timeout must be 100–10000 ms")
        with ExitStack() as session:
            self._configure_capture(session, serial)
            session.callback(self._stop_grab, serial, camera)
            result = camera.GrabOne(
                timeout_ms, self._sdk().TimeoutHandling_ThrowException
            )
            session.callback(result.Release)
            return self._encode(camera, result, self._check_result(result))

    def capture_head(
        self, master: str, followers: tuple[str, ...], timeout_ms: int, max_bytes: int
    ) -> dict[str, CapturedImage]:
        if not 100 <= timeout_ms <= 10000:
            raise CameraError("Capture timeout must be 100–10000 ms")
        cameras = {serial: self._camera(serial) for serial in (*followers, master)}
        sdk = self._sdk()
        handling = sdk.TimeoutHandling_ThrowException

        with ExitStack() as session:
            self._temporary_feature(session, master, "LineSelector", "Line2")
            if any(
                self._feature(master, name).GetValue() != expected
                for name, expected in (
                    ("LineMode", "Output"),
                    ("LineSource", "ExposureActive"),
                    ("LineInverter", False),
                )
            ):
                raise CameraError(
                    f"Diffuse camera {master} must have Line 2 set to non-inverted "
                    "Exposure Active output for this head test"
                )
            self._configure_capture(session, master, mode="SingleFrame")
            for serial in followers:
                self._configure_capture(session, serial, follower=True)
                self._temporary_feature(
                    session, serial, "AcquisitionStatusSelector", "FrameTriggerWait"
                )

            deadline = monotonic() + timeout_ms / 1000

            def remaining_ms():
                remaining = ceil((deadline - monotonic()) * 1000)
                if remaining <= 0:
                    raise CameraError("Head capture timed out")
                return remaining

            # AcquisitionStart exposes Diffuse immediately with Trigger Mode Off.
            # Arm and check all Line 1 followers before starting that camera.
            for serial, camera in cameras.items():
                session.callback(self._stop_grab, serial, camera)
                try:
                    remaining_ms()
                    camera.StartGrabbingMax(
                        1, sdk.GrabStrategy_OneByOne, sdk.GrabLoop_ProvidedByUser
                    )
                    if serial != master and not camera.WaitForFrameTriggerReady(
                        remaining_ms(), handling
                    ):
                        raise CameraError("Frame Start trigger is not ready")
                except Exception as error:
                    raise CameraError(
                        f"Camera {serial} failed to start acquisition: {error}"
                    ) from error

            results = {}
            for serial, camera in cameras.items():
                try:
                    result = camera.RetrieveResult(remaining_ms(), handling)
                    session.callback(result.Release)
                    results[serial] = (result, self._check_result(result))
                except Exception as error:
                    raise CameraError(
                        f"Camera {serial} did not deliver a triggered frame: {error}"
                    ) from error

            images = {}
            size = 0
            for serial, (result, captured_at) in results.items():
                image = self._encode(cameras[serial], result, captured_at)
                size += len(image.png)
                if size > max_bytes:
                    raise CameraError(
                        "Camera preview set exceeds the station memory limit"
                    )
                images[serial] = image
            return images

    def disconnect(self, serial: str) -> None:
        camera = self._cameras.get(serial)
        if camera is not None:
            camera.Close()
            self._cameras.pop(serial, None)
            self._failed_sessions.discard(serial)

    def close(self):
        failures = []
        for serial in list(self._cameras):
            try:
                self.disconnect(serial)
            except Exception as error:
                failures.append(error)
        if failures:
            raise ExceptionGroup("Camera cleanup failed", failures)
