"""Manual settings regression tests; temporary storage, no HALCON or machine calls."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.core.config import settings
from app.models.schemas import (
    CameraSlot,
    CameraSystemConfig,
    SystemSettings,
    UserSession,
)
from app.services.settings_service import (
    persist_settings,
    timeout_schedule,
    validate_camera_system,
)
from pydantic import ValidationError


class ManualSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="manual-settings-test-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def camera(self, **overrides):
        return CameraSlot(
            id="cam-h",
            channel="h",
            display_name="Telecentric",
            mac_address="00:30:53:2C:5B:AB",
            **overrides,
        )

    def test_camera_manual_numeric_limits(self):
        bounds = {
            "exposure_us": (28, 10_000_000),
            "black_level": (0, 600),
            "gain": (0, 490),
            "width": (1, 2456),
            "height": (1, 2058),
            "offset_x": (0, 2455),
            "offset_y": (0, 2057),
            "line_debouncer_time_us": (0, 100),
            "pulse_width_us": (0, 200000),
            "current_a": (0, 4),
            "led_channel": (1, 16),
        }
        for field, (minimum, maximum) in bounds.items():
            for valid in (minimum, maximum):
                self.assertEqual(getattr(self.camera(**{field: valid}), field), valid)
            for invalid in (minimum - 1, maximum + 1):
                with (
                    self.subTest(field=field, invalid=invalid),
                    self.assertRaises(ValidationError),
                ):
                    self.camera(**{field: invalid})
        with self.assertRaises(ValidationError):
            self.camera(current_a=float("nan"))

    def test_camera_mac_head_channel_and_legacy_slots(self):
        validate_camera_system(CameraSystemConfig())
        legacy = CameraSlot(
            id="cam-f",
            channel="f",
            display_name="Diffuse",
            mac_address="UNASSIGNED",
            assigned=False,
        )
        validate_camera_system(CameraSystemConfig(cameras=[legacy]))
        normalized = CameraSlot(
            id="cam",
            channel="n",
            display_name="Diffuse",
            mac_address="00-30-53-2c-5b-ac",
        )
        self.assertEqual(normalized.mac_address, "00:30:53:2C:5B:AC")
        for overrides in (
            {"head": 0},
            {"head": 5},
            {"channel": "invalid"},
            {"mac_address": "not-a-MAC"},
            {"id": " "},
        ):
            data = self.camera().model_dump()
            data.update(overrides)
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                CameraSlot.model_validate(data)

    def test_camera_system_sensor_and_assignment_validation(self):
        for config in (
            CameraSystemConfig(cameras=[self.camera(width=2456, offset_x=1)]),
            CameraSystemConfig(cameras=[self.camera(height=2058, offset_y=1)]),
            CameraSystemConfig(head_count=0),
            CameraSystemConfig(cameras=[self.camera(head=2)]),
            CameraSystemConfig(cameras=[self.camera(), self.camera()]),
        ):
            with (
                self.subTest(config=config.model_dump()),
                self.assertRaises(ValueError),
            ):
                validate_camera_system(config)
        diffuse = CameraSlot(
            id="cam-n",
            channel="n",
            display_name="Diffuse",
            mac_address="UNASSIGNED",
            assigned=False,
        )
        legacy = diffuse.model_copy(update={"id": "cam-f", "channel": "f"})
        with self.assertRaisesRegex(ValueError, "more than one"):
            validate_camera_system(CameraSystemConfig(cameras=[diffuse, legacy]))
        with self.assertRaisesRegex(ValueError, "MAC address"):
            validate_camera_system(
                CameraSystemConfig(
                    cameras=[diffuse.model_copy(update={"assigned": True})]
                )
            )

    def test_system_address_and_parameter_validation(self):
        valid = SystemSettings(image_format="TIF", csv_retention_minutes=0)
        self.assertEqual(valid.image_format, "TIF")
        self.assertEqual(valid.defect_overlay_overlap, "show-both")
        for key, value in (
            ("defect_overlay_overlap", "unknown"),
            ("plc_port", 65536),
            ("plc_port", 0),
            ("csv_retention_minutes", -1),
            ("autologoff_minutes", 121),
            ("csv_memory_interval_minutes", 1441),
            ("camera_trigger_pulse_distance_ms", 0),
            ("image_processing_timeout_ms", 0),
            ("triggerbox_ip", "256.0.0.1"),
            ("plc_ams_net_id", "1.2.3.4"),
            ("spc_image_path", " "),
        ):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                SystemSettings(**{key: value})

    def test_active_settings_and_outbox_include_complete_config_and_audit(self):
        config = SystemSettings(
            image_format="TIF",
            defect_overlay_overlap="prefer-last",
            channel_labels={
                "h": "Telecentric",
                "d": "Dark Field",
                "n": "Diffuse",
                "p": "Phase",
            },
        )
        session = UserSession(username="service.test", role="Service", logged_in=True)
        outbox = persist_settings(self.root, config, session)
        self.assertEqual(
            SystemSettings.model_validate_json(
                (self.root / "system_settings.json").read_text()
            ),
            config,
        )
        exported = json.loads(outbox.read_text())
        self.assertEqual(
            {key: exported[key] for key in config.model_dump()}, config.model_dump()
        )
        self.assertEqual(exported["_audit"]["saved_by"], "service.test")
        self.assertEqual(exported["_audit"]["role"], "Service")
        self.assertIn("+00:00", exported["_audit"]["saved_at"])
        self.assertEqual(list(self.root.rglob(".*-")), [])

    def test_failed_active_write_does_not_replace_outbox_or_active(self):
        import app.services.settings_service as service

        initial = SystemSettings(image_format="BMP")
        session = UserSession(username="admin", role="Administrator", logged_in=True)
        path = persist_settings(self.root, initial, session)
        before = path.read_bytes()
        active_before = (self.root / "system_settings.json").read_bytes()
        replace = service._replace_bytes

        def fail_active(target, content):
            if target.name == "system_settings.json":
                raise OSError("test storage failure")
            return replace(target, content)

        with (
            patch.object(service, "_replace_bytes", side_effect=fail_active),
            self.assertRaises(OSError),
        ):
            persist_settings(self.root, SystemSettings(image_format="TIF"), session)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(
            (self.root / "system_settings.json").read_bytes(), active_before
        )

    def test_manual_timeout_formula_all_supported_capacities(self):
        config = SystemSettings(
            camera_trigger_pulse_distance_ms=150, image_processing_timeout_ms=2500
        )
        for capacity in (1, 12, 14, 16, 64):
            schedule = timeout_schedule(config, capacity)
            rows = schedule["positions"]
            self.assertEqual(len(rows), capacity)
            self.assertEqual(rows[0]["allowed_time_ms"], (capacity - 1) * 150 + 2500)
            self.assertEqual(rows[-1]["allowed_time_ms"], 2500)
            self.assertFalse(schedule["runtime_enforced"])
            for index, row in enumerate(rows):
                self.assertEqual(row["trigger_offset_ms"], index * 150)
                self.assertEqual(
                    row["allowed_time_ms"] + row["trigger_offset_ms"],
                    row["deadline_ms"],
                )
        with self.assertRaises(ValueError):
            timeout_schedule(config, 0)

    def test_route_settings_permissions_validation_and_outbox(self):
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(settings, "storage_root", self.temporary.name)
            )
            stack.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
            # Import route services only after isolating storage/native settings.
            from app.api import routes
            from fastapi import FastAPI
            from fastapi.testclient import TestClient

            state = routes.state
            stack.enter_context(patch.object(state, "MODE", "SETUP"))
            stack.enter_context(
                patch.object(state, "SYSTEM_SETTINGS", SystemSettings())
            )
            stack.enter_context(
                patch.object(
                    state,
                    "SESSION",
                    UserSession(
                        username="service.test", role="Service", logged_in=True
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "app.services.auth_sessions.session_user",
                    side_effect=lambda _token: state.SESSION,
                )
            )
            app = FastAPI()
            app.include_router(routes.router)
            client = stack.enter_context(TestClient(app))
            data = SystemSettings(image_format="TIF").model_dump()
            response = client.put("/api/v1/system/settings", json=data)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), data)
            self.assertTrue((self.root / "Outbox/Machine/Settings.json").exists())
            state.SESSION = UserSession(
                username="operator", role="Operator", logged_in=True
            )
            self.assertEqual(
                client.put("/api/v1/system/settings", json=data).status_code, 403
            )
            state.SESSION = UserSession(
                username="admin", role="Administrator", logged_in=True
            )
            state.MODE = "AUTO"
            self.assertEqual(
                client.put("/api/v1/system/settings", json=data).status_code, 409
            )
            state.MODE = "SETUP"
            self.assertEqual(
                client.put(
                    "/api/v1/system/settings",
                    json={**data, "image_processing_timeout_ms": -1},
                ).status_code,
                422,
            )
            with patch(
                "app.api.endpoints.system.get_tray_layout",
                return_value={"images_per_tray": 14},
            ):
                schedule = client.get("/api/v1/system/timeout-table").json()
            self.assertEqual(schedule["positions"][0]["allowed_time_ms"], 4450)
            self.assertEqual(schedule["positions"][-1]["allowed_time_ms"], 2500)


if __name__ == "__main__":
    unittest.main()
