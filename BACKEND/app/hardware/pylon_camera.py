"""Local Basler pylon adapter. All access belongs to the camera worker lane."""

from datetime import datetime, timezone
from io import BytesIO
from math import isfinite

from PIL import Image

from app.hardware.contracts import CameraError as CameraError
from app.hardware.contracts import CapturedImage as CapturedImage

MAX_FRAME_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 32_000_000


class PylonCameraDriver:
    """Persistent handles, serial identity, explicit free-run test snapshots only."""

    def __init__(self):
        self._pylon = None
        self._genicam = None
        self._cameras = {}
        self._trigger_values = {}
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

    def _parameter(self, camera, names):
        node = self._node(camera, names)
        if node is None:
            return None
        return {
            "value": float(node.GetValue()),
            "min": float(node.GetMin()),
            "max": float(node.GetMax()),
            "writable": bool(self._genicam.IsWritable(node)),
        }

    def status(self, serial: str) -> dict:
        camera = self._camera(serial)
        return {
            "serial": serial,
            "connected": True,
            "exposure_us": self._parameter(camera, ("ExposureTime", "ExposureTimeAbs")),
            "gain": self._parameter(camera, ("Gain", "GainRaw")),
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
            camera.Open()
            camera.MaxNumBuffer.SetValue(2)
            # Explicit test acquisition, not PLC/hardware-triggered production.
            # Do not silently inherit a stale acquisition queue from pylon Viewer.
            trigger = self._node(camera, ("TriggerMode",))
            if trigger is not None and self._genicam.IsWritable(trigger):
                self._trigger_values[serial] = (trigger, trigger.GetValue())
                trigger.SetValue("Off")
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
        self, serial: str, exposure_us: float | None, gain: float | None
    ) -> dict:
        camera = self._camera(serial)
        changes = []
        for value, names in (
            (exposure_us, ("ExposureTime", "ExposureTimeAbs")),
            (gain, ("Gain", "GainRaw")),
        ):
            if value is None:
                continue
            node = self._node(camera, names)
            if node is None or not self._genicam.IsWritable(node):
                raise CameraError(
                    f"{names[0]} is unavailable or read-only on this camera"
                )
            if not isfinite(value) or not node.GetMin() <= value <= node.GetMax():
                raise CameraError(
                    f"{names[0]} must be between {node.GetMin()} and {node.GetMax()}"
                )
            # Validate every field before the first hardware write.
            previous = node.GetValue()
            if isinstance(previous, int):
                if value != int(value):
                    raise CameraError(f"{names[0]} requires a whole number")
                increment = int(node.GetInc())
                if increment > 0 and (int(value) - int(node.GetMin())) % increment:
                    raise CameraError(f"{names[0]} requires increments of {increment}")
            changes.append((node, previous, value))
        applied = []
        try:
            for node, previous, value in changes:
                applied.append((node, previous))
                node.SetValue(int(value) if isinstance(previous, int) else value)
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
        return self.status(serial)

    def capture(self, serial: str, timeout_ms: int = 3000) -> CapturedImage:
        camera = self._camera(serial)
        if not 100 <= timeout_ms <= 10000:
            raise CameraError("Capture timeout must be 100–10000 ms")
        result = None
        try:
            result = camera.GrabOne(
                timeout_ms, self._sdk().TimeoutHandling_ThrowException
            )
            if not result.GrabSucceeded():
                raise CameraError(f"Capture failed: {result.GetErrorDescription()}")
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
            return CapturedImage(
                png, width, height, pixel_format, datetime.now(timezone.utc).isoformat()
            )
        finally:
            try:
                if result is not None:
                    result.Release()
            finally:
                if camera.IsGrabbing():
                    camera.StopGrabbing()

    def disconnect(self, serial: str) -> None:
        camera = self._cameras.get(serial)
        if camera is not None:
            previous = self._trigger_values.get(serial)
            try:
                if previous is not None and camera.IsOpen():
                    previous[0].SetValue(previous[1])
            finally:
                camera.Close()
                self._cameras.pop(serial, None)
                self._trigger_values.pop(serial, None)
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
