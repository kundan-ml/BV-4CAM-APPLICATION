"""Disposable station/SDK fixtures. No physical devices or production data."""

import asyncio
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from app.core.config import settings
from app.core.workers import WorkLane, run_worker, shutdown_workers
from app.hardware.profiles import commissioning_profiles
from app.hardware.pylon_camera import CameraError, CapturedImage, PylonCameraDriver
from app.hardware.station import HardwareStation
from app.models.auth import UserSession
from app.models.hardware import CameraParameters, HardwareConfig


def config(serial="25510735", channel="n"):
    return HardwareConfig(
        cameras=[
            {"id": "camera-1", "name": "Camera 1", "serial": serial, "channel": channel}
        ]
    )


def four_camera_config():
    return HardwareConfig(cameras=commissioning_profiles()[0]["cameras"])


def png_frame():
    output = io.BytesIO()
    Image.new("L", (20, 12), 120).save(output, format="PNG")
    return CapturedImage(
        output.getvalue(), 20, 12, "Mono8", "2026-11-26T10:00:00+00:00"
    )


class FakeDriver:
    def __init__(self):
        self.opened = set()
        self.capture_count = 0

    def discover(self):
        return [
            {
                "serial": "25510735",
                "model": "fixture",
                "name": "Camera 1",
                "transport": "fixture",
                "ip": "",
                "mac": "",
            }
        ]

    def connect(self, serial):
        self.opened.add(serial)
        return self.status(serial)

    def status(self, serial):
        if serial not in self.opened:
            raise CameraError("Not connected")
        return {
            "serial": serial,
            "connected": True,
            "width": 20,
            "height": 12,
            "exposure_us": {"value": 100, "min": 1, "max": 10000, "writable": True},
            "gain": None,
        }

    def configure(self, serial, exposure_us, gain):
        return self.status(serial)

    def capture(self, serial, timeout_ms):
        self.status(serial)
        self.capture_count += 1
        return png_frame()

    def capture_head(self, master, followers, timeout_ms, max_bytes):
        return {
            serial: self.capture(serial, timeout_ms) for serial in (*followers, master)
        }

    def disconnect(self, serial):
        self.opened.discard(serial)

    def close(self):
        self.opened.clear()


class HardwareConfigTests(unittest.TestCase):
    def test_explicit_profile_has_correct_serial_wiring_and_does_not_apply_itself(self):
        expected = {"25510735": "n", "25502117": "h", "25634402": "p", "25502118": "d"}
        self.assertEqual(
            {item.serial: item.channel for item in four_camera_config().cameras},
            expected,
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hardware.json"
            station = HardwareStation(path, FakeDriver())
            self.assertEqual(station.snapshot()["config"]["cameras"], [])
            self.assertFalse(path.exists())
            profile = commissioning_profiles()[0]
            profile["cameras"][0]["serial"] = "changed-draft"
            self.assertEqual(
                commissioning_profiles()[0]["cameras"][0]["serial"], "25510735"
            )

    def make_head(self, directory):
        station = HardwareStation(Path(directory) / "hardware.json", FakeDriver())
        station.save(four_camera_config())
        return station

    def test_head_capture_publishes_four_real_frames_as_one_complete_set(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect_head(1)
            group, images = station.capture_head(1)
            self.assertEqual(
                [item.channel for item in group.frames], ["h", "d", "n", "p"]
            )
            self.assertEqual(len(images), 4)
            self.assertEqual(station.driver.capture_count, 4)
            self.assertEqual(group.acquisition_mode, "diffuse-triggered-test-snapshot")
            self.assertGreaterEqual(group.capture_span_ms, 0)
            for frame, image in zip(group.frames, images, strict=True):
                self.assertEqual(
                    station.preview(frame.camera_id, frame.sequence), image
                )

    def test_analysis_capture_preserves_the_published_registration_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect_head(1)
            preview, originals = station.capture_head(1)
            analysis, images = station.capture_head(1, publish_preview=False)
            self.assertEqual(len(images), 4)
            self.assertNotEqual(preview.capture_id, analysis.capture_id)
            reference, dark_field, *_ = preview.frames
            _, dark, telecentric = station.registration_preview(
                1, dark_field.camera_id, dark_field.sequence, reference.sequence
            )
            self.assertIs(dark, originals[1])
            self.assertIs(telecentric, originals[0])

    def test_head_connect_rollback_preserves_preexisting_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect("camera-2")  # h is first; keep this pre-existing handle.
            original = station.driver.connect

            def connect(serial):
                if serial == "25510735":
                    raise CameraError("fixture busy in pylon Viewer")
                return original(serial)

            with patch.object(station.driver, "connect", side_effect=connect):
                with self.assertRaisesRegex(CameraError, "pylon Viewer"):
                    station.connect_head(1)
            self.assertEqual(station.driver.opened, {"25502117"})
            self.assertEqual(set(station.connected), {"camera-2"})

    def test_failed_head_disconnect_attempts_every_camera_and_preserves_failed_handle(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect_head(1)
            original = station.driver.disconnect

            def disconnect(serial):
                if serial == "25502117":
                    raise CameraError("fixture close failed")
                original(serial)

            with patch.object(station.driver, "disconnect", side_effect=disconnect):
                with self.assertRaisesRegex(CameraError, "close failed"):
                    station.disconnect_head(1)
            self.assertEqual(station.driver.opened, {"25502117"})
            self.assertEqual(set(station.connected), {"camera-2"})

    def test_failed_head_capture_cannot_mix_new_and_previous_previews(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect_head(1)
            previous, _ = station.capture_head(1)
            original = station.driver.capture

            def capture(serial, timeout_ms):
                if serial == "25510735":
                    raise CameraError("fixture timeout on third camera")
                return original(serial, timeout_ms)

            with patch.object(station.driver, "capture", side_effect=capture):
                with self.assertRaisesRegex(CameraError, "timeout"):
                    station.capture_head(1)
            self.assertEqual(station.previews, {})
            for frame in previous.frames:
                with self.assertRaisesRegex(CameraError, "expired"):
                    station.preview(frame.camera_id, frame.sequence)

    def test_head_requires_complete_connected_mapping_before_first_exposure(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect("camera-1")
            with self.assertRaisesRegex(CameraError, "Connect all"):
                station.capture_head(1)
            self.assertEqual(station.driver.capture_count, 0)
            station.disconnect("camera-1")
            station.save(config())
            with self.assertRaisesRegex(CameraError, "four enabled"):
                station.capture_head(1)

    def test_complete_head_preview_must_fit_cache_together(self):
        with tempfile.TemporaryDirectory() as directory:
            station = self.make_head(directory)
            station.connect_head(1)
            with patch(
                "app.hardware.station.MAX_PREVIEW_BYTES", len(png_frame().png) * 2
            ):
                with self.assertRaisesRegex(CameraError, "memory limit"):
                    station.capture_head(1)
            self.assertEqual(station.previews, {})

    def test_duplicate_serial_or_slot_is_rejected(self):
        first = config().model_dump()["cameras"][0]
        for second in (
            {**first, "id": "camera-2", "channel": "h"},
            {**first, "id": "camera-2", "serial": "other"},
        ):
            with self.assertRaises(ValidationError):
                HardwareConfig(cameras=[first, second])

    def test_invalid_channel_ids_and_nonfinite_parameters_fail(self):
        for field, value in (
            ("channel", "f"),
            ("serial", "../unsafe"),
            ("id", "../unsafe"),
        ):
            camera = config().cameras[0].model_dump()
            camera[field] = value
            with self.assertRaises(ValidationError):
                HardwareConfig(cameras=[camera])
        with self.assertRaises(ValidationError):
            CameraParameters(exposure_us=float("nan"))

    def test_station_preview_sequence_and_assignments_survive_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hardware.json"
            station = HardwareStation(path, FakeDriver())
            station.save(config())
            station.connect("camera-1")
            first, _ = station.capture("camera-1")
            second, _ = station.capture("camera-1")
            with self.assertRaisesRegex(CameraError, "expired"):
                station.preview("camera-1", first.sequence)
            self.assertEqual(station.preview("camera-1", second.sequence).width, 20)
            with self.assertRaisesRegex(CameraError, "Disconnect"):
                station.save(config())
            station.close()
            restored = HardwareStation(path, FakeDriver())
            self.assertEqual(restored.config(), config())
            self.assertEqual(restored.connected, {})

    def test_corrupt_configuration_is_not_silently_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hardware.json"
            path.write_bytes(b"broken existing config")
            station = HardwareStation(path, FakeDriver())
            with self.assertRaises(ValueError):
                station.snapshot()
            self.assertEqual(path.read_bytes(), b"broken existing config")

    def test_failed_capture_clears_stale_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            station = HardwareStation(Path(directory) / "hardware.json", FakeDriver())
            station.save(config())
            station.connect("camera-1")
            first, _ = station.capture("camera-1")
            with patch.object(
                station.driver, "capture", side_effect=CameraError("timeout")
            ):
                with self.assertRaises(CameraError):
                    station.capture("camera-1")
            with self.assertRaises(CameraError):
                station.preview("camera-1", first.sequence)

    def test_preview_memory_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            station = HardwareStation(Path(directory) / "hardware.json", FakeDriver())
            station.save(
                HardwareConfig(
                    cameras=[
                        config().cameras[0],
                        {
                            "id": "camera-2",
                            "name": "Two",
                            "serial": "other",
                            "channel": "h",
                        },
                    ]
                )
            )
            station.connect("camera-1")
            station.connect("camera-2")
            with patch(
                "app.hardware.station.MAX_PREVIEW_BYTES", len(png_frame().png) + 1
            ):
                first, _ = station.capture("camera-1")
                second, _ = station.capture("camera-2")
            with self.assertRaises(CameraError):
                station.preview("camera-1", first.sequence)
            self.assertTrue(station.preview("camera-2", second.sequence))


class DriverTests(unittest.TestCase):
    def test_failed_startup_retains_failed_handle_until_cleanup_can_retry(self):
        driver = PylonCameraDriver()
        info, factory, camera = Mock(), Mock(), Mock()
        info.GetSerialNumber.return_value = "selected"
        factory.EnumerateDevices.return_value = [info]
        camera.Close.side_effect = OSError("fixture close failure")
        driver._pylon = SimpleNamespace(
            TlFactory=SimpleNamespace(GetInstance=lambda: factory),
            InstantCamera=Mock(return_value=camera),
            RegistrationMode_ReplaceAll=1,
            Cleanup_None=0,
        )
        with (
            patch.object(driver, "_node", return_value=None),
            patch.object(
                driver, "status", side_effect=ValueError("fixture read failure")
            ),
        ):
            with self.assertRaisesRegex(CameraError, "cleanup failed"):
                driver.connect("selected")
        self.assertIn("selected", driver._cameras)
        with self.assertRaisesRegex(CameraError, "cleanup failed"):
            driver._camera("selected")
        camera.Close.side_effect = None
        driver.close()
        self.assertEqual(driver._cameras, {})

    def test_connect_uses_serial_not_discovery_order_and_keeps_roi(self):
        driver = PylonCameraDriver()
        wrong, right = Mock(), Mock()
        wrong.GetSerialNumber.return_value = "wrong"
        right.GetSerialNumber.return_value = "selected"
        factory = Mock()
        factory.EnumerateDevices.return_value = [wrong, right]
        camera = Mock()
        driver._pylon = SimpleNamespace(
            TlFactory=SimpleNamespace(GetInstance=lambda: factory),
            InstantCamera=Mock(return_value=camera),
            RegistrationMode_ReplaceAll=1,
            Cleanup_None=0,
        )
        with (
            patch.object(driver, "_node", return_value=None),
            patch.object(
                driver, "status", return_value={"serial": "selected", "connected": True}
            ),
        ):
            driver.connect("selected")
        factory.CreateDevice.assert_called_once_with(right)
        camera.RegisterConfiguration.assert_called_once_with(None, 1, 0)
        camera.Width.SetValue.assert_not_called()
        camera.Height.SetValue.assert_not_called()
        camera.MaxNumBuffer.SetValue.assert_called_once_with(2)
        driver.close()

    def test_missing_sdk_is_a_clear_error_not_a_dummy_camera(self):
        driver = PylonCameraDriver()
        real_import = __import__

        def missing(name, *args, **kwargs):
            if name == "pypylon":
                raise ImportError("fixture")
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=missing):
            with self.assertRaisesRegex(CameraError, "SDK unavailable"):
                driver.discover()

    @unittest.skipUnless(
        importlib.util.find_spec("pypylon"), "Optional Basler SDK not installed"
    )
    def test_real_sdk_emulator_connect_capture_parameters_and_cleanup(self):
        # A separate process opts into emulator discovery. It never opens any
        # physical camera that might also be connected to a CI/developer PC.
        script = """
from app.hardware.pylon_camera import PylonCameraDriver
from contextlib import ExitStack
from io import BytesIO
from PIL import Image
driver=PylonCameraDriver()
try:
    emulated=[item for item in driver.discover() if item['transport']=='BaslerCamEmu']
    assert emulated, 'No explicit emulator device; no physical camera will be opened'
    serial=emulated[0]['serial']
    state=driver.connect(serial)
    width=state['parameters']['width']
    target_width=int(width['value'])-width['step']
    updated=driver.configure(serial, 500.0, None, width=target_width, reverse_x=True)
    assert updated['exposure_us']['value']==500.0
    assert updated['parameters']['reverse_x']['value']==1
    assert updated['parameters']['width']['value']==target_width
    from app.hardware.pfs import identified_stream, imported_parameters
    from pathlib import Path
    from tempfile import TemporaryDirectory
    model, native = driver.export_pfs(serial)
    exported = identified_stream(native, serial, model)
    parameters, _ = imported_parameters(exported, serial, model)
    assert parameters.width == target_width and parameters.reverse_x
    with TemporaryDirectory() as folder:
        path = Path(folder) / "native.pfs"
        path.write_bytes(exported)
        # SDK Load is tested only on the disposable camera emulator.
        driver._sdk().FeaturePersistence.Load(str(path), driver._camera(serial).GetNodeMap(), True)
    frame=driver.capture(serial)
    assert frame.width==target_width
    assert Image.open(BytesIO(frame.png)).size==(frame.width,frame.height)
    camera=driver._camera(serial)
    sdk=driver._sdk()
    with ExitStack() as session:
        driver._configure_capture(session, serial, mode="SingleFrame")
        session.callback(driver._stop_grab, serial, camera)
        assert camera.TriggerMode.GetValue()=="Off"
        camera.StartGrabbingMax(1, sdk.GrabStrategy_OneByOne, sdk.GrabLoop_ProvidedByUser)
        handling=sdk.TimeoutHandling_ThrowException
        result=camera.RetrieveResult(1000, handling)
        session.callback(result.Release)
        assert result.GrabSucceeded()
    driver.disconnect(serial)
    assert serial not in driver._cameras
finally:
    driver.close()
"""
        process = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).parents[1],
            env={**os.environ, "PYLON_CAMEMU": "1"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def make_driver(self, successful=True):
        driver = PylonCameraDriver()
        result = Mock()
        result.GrabSucceeded.return_value = successful
        result.GetWidth.return_value = 20
        result.GetHeight.return_value = 12
        result.Array.copy.return_value = object()
        camera = Mock()
        camera.IsOpen.return_value = True
        camera.PixelFormat.GetValue.return_value = "Mono8"
        camera.GrabOne.return_value = result
        driver._cameras["serial"] = camera
        driver._pylon = SimpleNamespace(TimeoutHandling_ThrowException=1)
        return driver, camera, result

    @unittest.skipUnless(
        importlib.util.find_spec("pypylon"), "Optional Basler SDK not installed"
    )
    def test_real_sdk_rejects_unsuitable_master_output_without_grabbing(self):
        script = """
from app.hardware.pylon_camera import CameraError, PylonCameraDriver
from app.hardware.station import HardwareStation
from app.models.hardware import HardwareConfig
from pathlib import Path
from tempfile import TemporaryDirectory
driver=PylonCameraDriver()
try:
    devices=[item for item in driver.discover() if item['transport']=='BaslerCamEmu']
    assert len(devices)>=4, 'Only explicit emulators may be opened'
    with TemporaryDirectory() as directory:
        station=HardwareStation(Path(directory)/'hardware.json', driver)
        station.save(HardwareConfig(cameras=[dict(id=f'cam-{i}',name=f'Emulator {i}',serial=device['serial'],channel=channel) for i,(device,channel) in enumerate(zip(devices[:4],('h','d','n','p'),strict=True))]))
        station.connect_head(1)
        serial=devices[2]['serial']
        camera=driver._camera(serial)
        selected=camera.LineSelector.GetValue()
        try:
            station.capture_head(1)
        except CameraError as error:
            assert 'Exposure Active output' in str(error), str(error)
        else:
            raise AssertionError('Emulator has no Exposure Active output by default')
        assert camera.LineSelector.GetValue()==selected
        assert not station.previews
        assert all(not device.IsGrabbing() for device in driver._cameras.values())
        station.disconnect_head(1)
        assert not station.connected
finally:
    driver.close()
"""
        process = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(__file__).parents[1],
            env={**os.environ, "PYLON_CAMEMU": "4"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_releases_buffer_on_success_and_encode_failure(self):
        driver, camera, result = self.make_driver()
        self.enterContext(patch.object(driver, "_configure_capture"))
        with patch(
            "app.hardware.pylon_camera.Image.fromarray",
            return_value=Image.new("L", (20, 12)),
        ):
            captured = driver.capture("serial")
        self.assertEqual(Image.open(io.BytesIO(captured.png)).size, (20, 12))
        result.Release.assert_called_once()
        result.Release.reset_mock()
        with patch(
            "app.hardware.pylon_camera.Image.fromarray",
            side_effect=ValueError("encode failed"),
        ):
            with self.assertRaisesRegex(ValueError, "encode"):
                driver.capture("serial")
        result.Release.assert_called_once()

    def test_failed_result_and_timeout_never_yield_an_image(self):
        driver, camera, result = self.make_driver(False)
        self.enterContext(patch.object(driver, "_configure_capture"))
        with self.assertRaises(CameraError):
            driver.capture("serial")
        result.Release.assert_called_once()
        camera.GrabOne.side_effect = TimeoutError("fixture timeout")
        result.Release.reset_mock()
        with self.assertRaises(TimeoutError):
            driver.capture("serial")
        result.Release.assert_not_called()

    def test_head_arms_followers_before_diffuse_and_restores_settings(self):
        for failed_follower in (None, "dark"):
            with self.subTest(failed_follower=failed_follower):
                driver = PylonCameraDriver()
                driver._pylon = SimpleNamespace(
                    TimeoutHandling_ThrowException=1,
                    GrabStrategy_OneByOne=2,
                    GrabLoop_ProvidedByUser=3,
                )
                driver._genicam = SimpleNamespace(
                    IsWritable=lambda _: True,
                    IsAvailable=lambda _: True,
                )
                master, followers = "diffuse", ("telecentric", "dark", "phase")
                serials = (*followers, master)
                features = {}
                settings = []
                results = {}
                armed = []
                ready = []
                triggered = False

                def start(serial, count):
                    nonlocal triggered
                    self.assertEqual(count, 1)
                    if serial == master:
                        self.assertEqual(armed, list(followers))
                        self.assertEqual(ready, list(followers))
                        self.assertEqual(
                            features[serial]["TriggerMode"].GetValue(), "Off"
                        )
                        self.assertEqual(
                            features[serial]["AcquisitionMode"].GetValue(),
                            "SingleFrame",
                        )
                        armed.append(serial)
                        triggered = True
                        return
                    self.assertEqual(features[serial]["TriggerMode"].GetValue(), "On")
                    self.assertEqual(
                        features[serial]["TriggerSource"].GetValue(), "Line1"
                    )
                    self.assertEqual(
                        features[serial]["TriggerActivation"].GetValue(), "RisingEdge"
                    )
                    armed.append(serial)

                def wait_ready(serial):
                    self.assertIn(serial, armed)
                    self.assertIn(serial, followers)
                    ready.append(serial)
                    return True

                def fetch(serial, timeout):
                    self.assertTrue(triggered)
                    self.assertLessEqual(timeout, 3000)
                    if serial == failed_follower:
                        raise TimeoutError("no rising edge")
                    return results[serial]

                for serial in serials:
                    initial = {
                        "AcquisitionMode": "Continuous"
                        if serial == master
                        else "SingleFrame",
                        "TriggerSelector": "FrameStart",
                        "TriggerMode": "On" if serial == master else "Off",
                        "TriggerSource": "Line3",
                        "TriggerActivation": "FallingEdge",
                        "LineSelector": "Line1",
                        "LineMode": "Output",
                        "LineSource": "ExposureActive",
                        "LineInverter": False,
                        "AcquisitionStatusSelector": "FrameBurstTriggerWait",
                    }
                    state = initial.copy()
                    settings.append((state, initial))
                    nodes = {}
                    for name in initial:
                        node = Mock(
                            wraps=SimpleNamespace(
                                GetValue=lambda state=state, name=name: state[name],
                                SetValue=lambda value, state=state, name=name: (
                                    state.update({name: value})
                                ),
                            )
                        )
                        nodes[name] = node
                    nodes["TriggerSelector"].GetEntries = lambda: [
                        SimpleNamespace(GetSymbolic=lambda: "FrameStart")
                    ]
                    features[serial] = nodes
                    camera = driver._cameras[serial] = Mock()
                    camera.StartGrabbingMax.side_effect = (
                        lambda count, *_, serial=serial: start(serial, count)
                    )
                    camera.WaitForFrameTriggerReady.side_effect = (
                        lambda *_, serial=serial: wait_ready(serial)
                    )
                    camera.RetrieveResult.side_effect = (
                        lambda timeout, _, serial=serial: fetch(serial, timeout)
                    )
                    camera.StopGrabbing.side_effect = lambda serial=serial: (
                        armed.remove(serial)
                    )
                    results[serial] = Mock()
                with (
                    patch.object(
                        driver, "_feature", side_effect=lambda s, n: features[s][n]
                    ),
                    patch.object(driver, "_encode", return_value=png_frame()) as encode,
                ):
                    if failed_follower:
                        with self.assertRaisesRegex(
                            CameraError, "dark.*no rising edge"
                        ):
                            driver.capture_head(master, followers, 3000, 10000)
                        encode.assert_not_called()
                        results["telecentric"].Release.assert_called_once()
                    else:
                        images = driver.capture_head(master, followers, 3000, 10000)
                        self.assertEqual(set(images), set(serials))
                        for result in results.values():
                            result.Release.assert_called_once()
                self.assertEqual(armed, [])
                driver._cameras[master].ExecuteSoftwareTrigger.assert_not_called()
                for current, initial in settings:
                    self.assertEqual(current, initial)

    def test_parameter_range_validated_before_any_write(self):
        driver, camera, result = self.make_driver()
        driver._genicam = SimpleNamespace(IsWritable=lambda _: True)
        exposure, gain = Mock(), Mock()
        for node in (exposure, gain):
            node.GetValue.return_value = 10.0
            node.GetMin.return_value = 1.0
            node.GetMax.return_value = 100.0
        with patch.object(driver, "_node", side_effect=[exposure, gain]):
            with self.assertRaisesRegex(CameraError, "between"):
                driver.configure("serial", 20, 1000)
        exposure.SetValue.assert_not_called()

    def test_cleanup_attempts_every_camera_even_when_one_close_fails(self):
        driver, camera, _ = self.make_driver()
        camera.Close.side_effect = RuntimeError("failed")
        second = Mock()
        driver._cameras["second"] = second
        with self.assertRaises(ExceptionGroup):
            driver.close()
        second.Close.assert_called_once()


class CameraApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.stack = ExitStack()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(settings, "storage_root", self.temporary.name)
        )
        from app.api.endpoints import focus, hardware
        from app.services import jobs, system_state

        self.routes = hardware
        self.state = system_state
        self.identity = UserSession(
            username="fixture", role="Administrator", logged_in=True
        )
        self.stack.enter_context(
            patch.object(system_state, "current_session", lambda: self.identity)
        )
        self.stack.enter_context(patch.object(system_state, "MODE", "SETUP"))
        self.stack.enter_context(patch.object(system_state, "add_log"))
        self.stack.enter_context(patch.object(jobs, "JOBS", {}))
        self.stack.enter_context(patch.object(hardware, "JOBS", jobs.JOBS))
        self.stack.enter_context(patch.object(jobs, "TASKS", {}))
        self.stack.enter_context(patch.object(hardware, "TASKS", jobs.TASKS))
        self.stack.enter_context(patch.object(jobs, "JOB_RESULTS", {}))
        self.stack.enter_context(patch.object(jobs, "_INSPECTION_DATASETS", {}))
        self.stack.enter_context(patch.object(jobs, "_CACHE_ERROR", None))
        self.station = HardwareStation(
            Path(self.temporary.name) / "hardware.json", FakeDriver()
        )
        self.station.save(config())
        self.stack.enter_context(
            patch.object(hardware, "station", lambda: self.station)
        )
        app = FastAPI()
        app.include_router(hardware.router)
        app.include_router(focus.router)
        self.client = self.stack.enter_context(TestClient(app))
        self.addCleanup(shutdown_workers)

    def test_auth_setup_gates_and_no_fake_peripheral_connections(self):
        self.identity = UserSession()
        self.assertEqual(self.client.get("/hardware").status_code, 403)
        self.identity = UserSession(
            username="operator", role="Operator", logged_in=True
        )
        self.assertEqual(self.client.post("/hardware/discover").status_code, 403)
        self.identity = UserSession(
            username="admin", role="Administrator", logged_in=True
        )
        with patch.object(self.state, "MODE", "AUTO"):
            self.assertEqual(self.client.post("/hardware/discover").status_code, 409)
        response = self.client.get("/hardware")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["connected"], {})

    def test_capture_and_preview_do_not_create_history(self):
        self.assertEqual(
            self.client.post("/hardware/cameras/camera-1/connect").status_code, 200
        )
        response = self.client.post("/hardware/cameras/camera-1/capture", json={})
        self.assertEqual(response.status_code, 200, response.text)
        sequence = response.json()["sequence"]
        preview = self.client.get(
            f"/hardware/cameras/camera-1/preview?sequence={sequence}"
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(Image.open(io.BytesIO(preview.content)).size, (20, 12))
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())

    def test_focus_snap_evaluates_connected_camera_and_head_without_history(self):
        self.station.save(four_camera_config())
        self.station.connect_head(1)
        camera = next(item for item in self.station.config().cameras if item.channel == "n")
        self.identity = UserSession(username="operator", role="Operator", logged_in=True)
        self.assertEqual(self.client.get("/setup/focus/cameras").status_code, 200)
        for request, expected in [("general", {"n"}), ("lens", {"h", "d", "n", "p"})]:
            body = {"tab": request}
            if request == "general":
                body["camera_id"] = camera.id
            response = self.client.post("/setup/focus/live/1", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            self.assertEqual({row["channel"] for row in result["frames"]}, expected)
            self.assertEqual({row["channel"] for row in result["results"]}, expected)
            for row in result["results"]:
                self.assertEqual(row["raw"]["brightness"], 120)
            for frame in result["frames"]:
                preview = self.client.get(f"/hardware/cameras/{frame['camera_id']}/preview?sequence={frame['sequence']}")
                self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.client.post("/setup/focus/live/2", json={"tab": "general", "camera_id": camera.id}).status_code, 422)
        with patch.object(self.state, "MODE", "AUTO"):
            self.assertEqual(self.client.post("/setup/focus/live/1", json={"tab": "general"}).status_code, 409)
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())
        self.assertFalse((Path(self.temporary.name) / "uploads").exists())

    def test_pfs_uses_native_stream_and_requires_validation_before_write(self):
        from app.hardware.pfs import identified_stream, imported_parameters

        file = b"# {05D8C294-F295-4dfb-9D01-096BD04049F4}\n# GenApi persistence file\nGain\t7.0\nGevCurrentIPAddress\t42\nUserSetSave\t1\n"
        exported = identified_stream(file, "25510735", "fixture-camera")
        params, skipped = imported_parameters(exported, "25510735", "fixture-camera")
        self.assertEqual(params.model_dump(exclude_none=True), {"gain": 7.0})
        self.assertEqual(skipped, ["GevCurrentIPAddress", "UserSetSave"])
        with self.assertRaises(CameraError):
            imported_parameters(exported, "wrong-camera", "fixture-camera")
        with self.assertRaises(CameraError):
            imported_parameters(exported.replace(b"7.0", b"8.0"), "25510735", "fixture-camera")
        self.station.connect("camera-1")
        camera_state = {"serial": "25510735", "connected": True, "parameters": {"gain": {"value": 0, "min": 0, "max": 24, "writable": True}}}
        applied = {**camera_state, "parameters": {"gain": {**camera_state["parameters"]["gain"], "value": 7}}}
        self.station.driver.export_pfs = Mock(return_value=("fixture-camera", file))
        with patch.object(self.station.driver, "status", return_value=camera_state), patch.object(self.station.driver, "configure", return_value=applied) as configure:
            response = self.client.post("/hardware/cameras/camera-1/pfs", content=exported)
            self.assertEqual(response.status_code, 200, response.text)
            preview = response.json()
            configure.assert_not_called()
            self.assertEqual(self.client.post("/hardware/cameras/camera-1/pfs?apply=true", content=exported).status_code, 422)
            result = self.client.post("/hardware/cameras/camera-1/pfs", params={"apply": "true", "expected": preview["preview_id"]}, content=exported)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["readback"], {"gain": 7})
            self.assertTrue((self.station.path.parent / "camera-pfs-backups" / result.json()["backup"]).is_file())
            configure.assert_called_once_with("25510735", None, 7)

    def test_head_profile_and_snap_keep_history_unchanged(self):
        response = self.client.get("/hardware/profiles")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.station.config(), config())
        self.station.save(four_camera_config())
        response = self.client.post("/hardware/heads/1/connect")
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.post("/hardware/heads/1/capture", json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["frames"]), 4)
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())
        self.assertEqual(self.client.post("/hardware/heads/0/connect").status_code, 422)
        self.identity = UserSession(
            username="operator", role="Operator", logged_in=True
        )
        self.assertEqual(self.client.post("/hardware/heads/1/connect").status_code, 403)
        self.assertEqual(
            self.client.post("/hardware/heads/1/capture", json={}).status_code, 200
        )

    def test_bv_test_head_preview_stays_transient_and_groups_png_for_evaluate(self):
        from app.services.dataset_uploads import import_folder

        self.station.save(four_camera_config())
        self.station.connect_head(1)
        capture = self.client.post("/hardware/heads/1/capture", json={}).json()
        root = Path(self.temporary.name)
        self.assertFalse((root / "catalogs").exists())
        self.assertFalse((root / "uploads").exists())
        inputs = []
        for frame in capture["frames"]:
            response = self.client.get(
                f"/hardware/cameras/{frame['camera_id']}/preview",
                params={"sequence": frame["sequence"]},
            )
            self.assertEqual(response.status_code, 200)
            inputs.append((io.BytesIO(response.content), f"lens.{frame['channel']}.png"))
        dataset = import_folder(inputs, root / "evaluate", lambda path: path, "BV Test", "setup")
        self.assertEqual(len(dataset.samples), 1)
        self.assertEqual(set(dataset.samples[0].images), {"h", "d", "n", "p"})

    def test_head_inspection_calls_engine_once_with_four_sources_and_advances_one_position(
        self,
    ):
        from app.engines.registry import engines
        from app.services import camera_inspection, catalog, jobs

        self.station.save(four_camera_config())
        self.station.connect_head(1)
        model = Mock()
        model.inspect_lens.return_value = {
            "status": "NOK",
            "defects": [
                {"name": "Surface Imperfection", "channel": "n", "confidence": 0.9}
            ],
            "measurements": {},
        }
        with (
            patch.object(engines, "get", return_value=model) as get,
            patch.object(self.routes.storage_service, "enqueue_store"),
            patch.object(
                camera_inspection,
                "get_tray_layout",
                return_value={"images_per_tray": 2},
            ),
            patch.object(
                self.state,
                "SYSTEM_SETTINGS",
                self.state.SYSTEM_SETTINGS.model_copy(
                    update={"inspection_model_type": "rule-based"}
                ),
            ),
        ):
            first = self.client.post("/hardware/heads/1/inspect", json={})
            self.assertEqual(first.status_code, 200, first.text)
            # Restore station object to verify cursor continuity without any in-memory cursor.
            self.station.close()
            self.station = HardwareStation(self.station.path, FakeDriver())
            self.station.connect_head(1)
            second = self.client.post("/hardware/heads/1/inspect", json={})
            third = self.client.post("/hardware/heads/1/inspect", json={})
        for response in (second, third):
            self.assertEqual(response.status_code, 200, response.text)
        rows = [response.json() for response in (first, second, third)]
        self.assertEqual([item["position"] for item in rows], [1, 2, 1])
        self.assertEqual(rows[0]["dataset_id"], rows[1]["dataset_id"])
        self.assertNotEqual(rows[1]["dataset_id"], rows[2]["dataset_id"])
        self.assertEqual(model.inspect_lens.call_count, 3)
        model.inspect_available.assert_not_called()
        self.assertTrue(all(call.args == ("halcon",) for call in get.call_args_list))
        for call in model.inspect_lens.call_args_list:
            sources = call.args[0]
            self.assertEqual(set(sources), {"h", "d", "n", "p"})
            self.assertEqual(len(set(sources.values())), 4)
            for channel, path in sources.items():
                serial = next(
                    item.serial
                    for item in four_camera_config().cameras
                    if item.channel == channel
                )
                self.assertIn(serial, Path(path).name)
                with Image.open(path) as image:
                    self.assertEqual(image.size, (20, 12))
        saved = catalog.load_manifest(rows[0]["dataset_id"])
        self.assertEqual((saved.sample_count, saved.image_count), (2, 8))
        self.assertEqual(len(jobs.get_results(saved.id)), 2)
        self.assertEqual(
            jobs.live_snapshot()["results"][-1]["sample_id"], rows[-1]["sample_id"]
        )
        self.assertEqual(
            len(
                {item["measurements"]["capture_group"] for item in rows[0]["channels"]}
            ),
            1,
        )
        for row in rows[0]["channels"]:
            self.assertEqual(
                row["measurements"]["camera_serial"],
                next(
                    item.serial
                    for item in four_camera_config().cameras
                    if item.channel == row["channel"]
                ),
            )

    def test_failed_head_capture_never_calls_engine_or_creates_history(self):
        self.station.save(four_camera_config())
        self.station.connect_head(1)
        original = self.station.driver.capture

        def capture(serial, timeout_ms):
            if serial == "25634402":
                raise CameraError("fixture final camera failure")
            return original(serial, timeout_ms)

        with (
            patch.object(self.station.driver, "capture", side_effect=capture),
            patch.object(self.routes, "inspect_sample") as inspect,
        ):
            response = self.client.post("/hardware/heads/1/inspect", json={})
        self.assertEqual(response.status_code, 422, response.text)
        inspect.assert_not_called()
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())
        self.assertEqual(list(Path(self.temporary.name).glob("uploads/*/*.png")), [])

    def test_automatic_inspection_drains_current_frame_and_publishes_fresh_results(self):
        from app.core.camera_operations import AutomaticCameraRun
        from app.engines.registry import engines
        from app.services import jobs

        self.station.save(four_camera_config())
        self.identity = UserSession(username="operator", role="Operator", logged_in=True)
        runtime = AutomaticCameraRun()
        entered, release = threading.Event(), threading.Event()
        batches = []

        def infer(sources):
            batches.append(dict(sources))
            if len(batches) == 2:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("fixture release")
            return {"status": "NOK", "defects": [], "measurements": {}}

        model = Mock()
        model.inspect_lens.side_effect = infer
        with (
            patch.object(self.routes, "automatic_camera", runtime),
            patch("app.core.camera_operations.automatic_camera", runtime),
            patch.object(engines, "get", return_value=model),
            patch.object(self.routes.storage_service, "enqueue_store"),
        ):
            started = self.client.post("/hardware/automatic")
            self.assertEqual(started.status_code, 202, started.text)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.client.post("/hardware/automatic").status_code, 409)
                running = self.client.get("/hardware/automatic").json()
                self.assertEqual((running["mode"], running["completed"]), ("AUTO", 1))
                stopped = self.client.delete("/hardware/automatic")
                self.assertEqual(stopped.json()["status"], "stopping")
            finally:
                release.set()
                self.client.portal.call(runtime.shutdown)
            finished = self.client.get("/hardware/automatic").json()
        self.assertEqual((finished["status"], finished["mode"], finished["completed"]), ("idle", "SETUP", 2))
        self.assertEqual(len(batches), 2)
        self.assertEqual(set(batches[0]), {"h", "d", "n", "p"})
        self.assertTrue(set(batches[0].values()).isdisjoint(batches[1].values()))
        live_results = jobs.live_snapshot()["results"][-2:]
        self.assertEqual([row["position"] for row in live_results], [1, 2])
        self.assertTrue(all(row["category"] == "Automatic camera inspection" for row in live_results))

    def test_automatic_start_requires_operator_and_complete_assignments(self):
        from app.core.camera_operations import AutomaticCameraRun

        self.identity = UserSession()
        self.assertEqual(self.client.post("/hardware/automatic").status_code, 403)
        self.assertEqual(self.client.delete("/hardware/automatic").status_code, 403)
        self.identity = UserSession(username="operator", role="Operator", logged_in=True)
        runtime = AutomaticCameraRun()

        async def finish():
            await runtime.task

        with patch.object(self.routes, "automatic_camera", runtime):
            started = self.client.post("/hardware/automatic")
            self.assertEqual(started.status_code, 202, started.text)
            self.client.portal.call(finish)
            failed = self.client.get("/hardware/automatic").json()
        self.assertEqual((failed["status"], failed["mode"], failed["completed"]), ("failed", "SETUP", 0))
        self.assertIn("four enabled camera assignments", failed["error"])
        self.assertFalse(self.station.connected)

    def test_group_staging_failure_cleans_every_preallocated_source(self):
        from app.services import camera_inspection

        self.station.save(four_camera_config())
        self.station.connect_head(1)
        real_write = camera_inspection.replace_bytes
        writes = 0

        def write(*args):
            nonlocal writes
            writes += 1
            if writes == 3:
                raise OSError("fixture disk failure")
            real_write(*args)

        with patch.object(camera_inspection, "replace_bytes", side_effect=write):
            response = self.client.post("/hardware/heads/1/inspect", json={})
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(list(Path(self.temporary.name).glob("uploads/*/*.png")), [])
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())

    def test_group_cancellation_drains_inference_and_cleans_all_four_sources(self):
        from app.core.camera_operations import camera_inspection_active
        from app.engines.registry import engines
        from app.models.hardware import HeadInspectionRequest

        self.station.save(four_camera_config())
        self.station.connect_head(1)
        entered, release = threading.Event(), threading.Event()
        paths = []

        def infer(images):
            paths.extend(Path(path) for path in images.values())
            self.assertEqual(len(paths), 4)
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture release")
            self.assertTrue(all(path.is_file() for path in paths))
            return {"status": "NOK", "defects": [], "measurements": {}}

        model = Mock()
        model.inspect_lens.side_effect = infer

        async def exercise():
            task = asyncio.create_task(
                self.routes.inspect_head(HeadInspectionRequest(), 1)
            )
            try:
                for _ in range(300):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                task.cancel()
                await asyncio.sleep(0.02)
                self.assertTrue(camera_inspection_active())
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        with patch.object(engines, "get", return_value=model):
            asyncio.run(exercise())
        self.assertFalse(camera_inspection_active())
        self.assertTrue(paths)
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertFalse((Path(self.temporary.name) / "catalogs").exists())

    def test_group_cancellation_during_commit_keeps_every_referenced_source(self):
        from app.engines.registry import engines
        from app.models.hardware import HeadInspectionRequest
        from app.services import camera_inspection, catalog

        self.station.save(four_camera_config())
        self.station.connect_head(1)
        entered, release = threading.Event(), threading.Event()
        real_commit = camera_inspection.commit_capture

        def commit(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture release")
            real_commit(*args)

        model = Mock()
        model.inspect_lens.return_value = {
            "status": "NOK",
            "defects": [],
            "measurements": {},
        }

        async def exercise():
            task = asyncio.create_task(
                self.routes.inspect_head(HeadInspectionRequest(), 1)
            )
            try:
                for _ in range(300):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                task.cancel()
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        with (
            patch.object(engines, "get", return_value=model),
            patch.object(camera_inspection, "commit_capture", side_effect=commit),
        ):
            asyncio.run(exercise())
        manifests = list(Path(self.temporary.name).glob("catalogs/*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = catalog.load_manifest(manifests[0].stem)
        self.assertEqual((manifest.sample_count, manifest.image_count), (1, 4))
        self.assertEqual(camera_inspection.saved_trays(), {"1": manifest.id})
        self.assertTrue(
            all(
                Path(image.absolute_path).is_file()
                for image in manifest.samples[0].images.values()
            )
        )

    def test_inspection_commits_available_channel_and_advances_same_tray(self):
        from app.engines.registry import engines
        from app.services import camera_inspection, jobs

        fake = Mock()
        fake.inspect_available.return_value = {
            "status": "NOK",
            "engine": "fixture-ml",
            "defects": [
                {"name": "Surface Imperfection", "confidence": 0.9, "channel": "n"}
            ],
            "measurements": {},
        }
        self.client.post("/hardware/cameras/camera-1/connect")
        with (
            patch.object(engines, "get", return_value=fake),
            patch.object(self.routes.storage_service, "enqueue_store"),
            patch.object(self.routes, "selected_ml_engine", return_value="yolov8"),
            patch.object(
                camera_inspection,
                "get_tray_layout",
                return_value={"images_per_tray": 2},
            ),
        ):
            outputs = [
                self.client.post("/hardware/cameras/camera-1/inspect", json={})
                for _ in range(3)
            ]
        for response in outputs:
            self.assertEqual(response.status_code, 200, response.text)
        rows = [item.json() for item in outputs]
        self.assertEqual([item["position"] for item in rows], [1, 2, 1])
        self.assertEqual(rows[0]["dataset_id"], rows[1]["dataset_id"])
        self.assertNotEqual(rows[1]["dataset_id"], rows[2]["dataset_id"])
        self.assertEqual(rows[0]["channels"][0]["channel"], "n")
        self.assertEqual(
            rows[0]["channels"][0]["measurements"]["inspection_scope"],
            "available-illumination-test",
        )
        self.assertEqual(rows[0]["channels"][0]["measurements"]["width_px"], 20)
        for call in fake.inspect_available.call_args_list:
            self.assertEqual(set(call.args[0]), {"n"})
        self.assertEqual(jobs.live_snapshot()["results"][-1]["status"], "NOK")
        self.assertEqual(len(jobs.get_results(rows[0]["dataset_id"])), 2)

    def test_failed_inference_publishes_no_ok_and_no_manifest(self):
        from app.engines.registry import engines

        self.client.post("/hardware/cameras/camera-1/connect")
        with patch.object(engines, "get", side_effect=ValueError("model unavailable")):
            response = self.client.post("/hardware/cameras/camera-1/inspect", json={})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(list(Path(self.temporary.name).glob("catalogs/*.json")), [])
        self.assertEqual(list(Path(self.temporary.name).glob("uploads/*/*.png")), [])

    def test_station_halcon_with_one_camera_is_explicitly_rejected(self):
        from app.services import halcon_adapter

        self.client.post("/hardware/cameras/camera-1/connect")
        machine = self.state.SYSTEM_SETTINGS.model_copy(
            update={"inspection_model_type": "rule-based"}
        )
        with (
            patch.object(self.state, "SYSTEM_SETTINGS", machine),
            patch.object(halcon_adapter.engines, "get") as get,
        ):
            response = self.client.post(
                "/hardware/cameras/camera-1/inspect", json={"engine": "station"}
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("four illuminations", response.text)
        get.assert_not_called()

    def test_cancelled_inference_drains_before_private_source_is_removed(self):
        from app.core.camera_operations import camera_inspection_active
        from app.engines.registry import engines
        from app.models.hardware import CameraInspectionRequest

        entered, release = threading.Event(), threading.Event()

        def infer(images):
            self.assertTrue(Path(images["n"]).is_file())
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture release")
            self.assertTrue(Path(images["n"]).is_file())
            return {"status": "NOK", "defects": [], "measurements": {}}

        model = Mock()
        model.inspect_available.side_effect = infer
        self.station.connect("camera-1")

        async def exercise():
            task = asyncio.create_task(
                self.routes.inspect_camera("camera-1", CameraInspectionRequest())
            )
            try:
                for _ in range(300):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                task.cancel()
                await asyncio.sleep(0.02)
                self.assertTrue(camera_inspection_active())
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        with patch.object(engines, "get", return_value=model):
            asyncio.run(exercise())
        self.assertFalse(camera_inspection_active())
        self.assertEqual(list(Path(self.temporary.name).glob("uploads/*/*.png")), [])

    def test_cancellation_during_accepted_commit_keeps_referenced_source(self):
        from app.engines.registry import engines
        from app.models.hardware import CameraInspectionRequest
        from app.services import camera_inspection

        entered, release = threading.Event(), threading.Event()
        real_commit = camera_inspection.commit_capture

        def commit(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture release")
            real_commit(*args)

        model = Mock()
        model.inspect_available.return_value = {
            "status": "NOK",
            "defects": [],
            "measurements": {},
        }
        self.station.connect("camera-1")

        async def exercise():
            task = asyncio.create_task(
                self.routes.inspect_camera("camera-1", CameraInspectionRequest())
            )
            try:
                for _ in range(300):
                    if entered.is_set():
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                task.cancel()
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        with (
            patch.object(engines, "get", return_value=model),
            patch.object(camera_inspection, "commit_capture", side_effect=commit),
        ):
            asyncio.run(exercise())
        self.assertEqual(
            len(list(Path(self.temporary.name).glob("catalogs/*.json"))), 1
        )
        self.assertEqual(
            len(list(Path(self.temporary.name).glob("uploads/*/*.png"))), 1
        )


class HardwareWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await asyncio.to_thread(shutdown_workers)

    async def test_camera_io_never_occupies_inference_lane(self):
        entered, release = threading.Event(), threading.Event()

        def capture():
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture release")

        task = asyncio.create_task(run_worker(WorkLane.CAMERA, capture))
        try:
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.005)
            name = await asyncio.wait_for(
                run_worker(WorkLane.INFERENCE, lambda: threading.current_thread().name),
                2,
            )
            self.assertIn("inference", name)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task

    async def test_camera_test_blocks_batch_admission_and_releases_on_failure(self):
        from fastapi import HTTPException

        from app.core.camera_operations import (
            camera_inspection,
            camera_inspection_active,
        )
        from app.services.jobs import check_job_admission

        with self.assertRaisesRegex(ValueError, "fixture"):
            with camera_inspection():
                self.assertTrue(camera_inspection_active())
                with self.assertRaises(HTTPException):
                    check_job_admission()
                raise ValueError("fixture")
        self.assertFalse(camera_inspection_active())
