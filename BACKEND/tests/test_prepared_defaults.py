"""Exercise the desktop public-resource boundary without building or executing binaries."""

import importlib.util
import io
import json
import shutil
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SOURCE_ROOT = Path(__file__).resolve().parents[2]


def load_script(name: str, filename: str):
    specification = importlib.util.spec_from_file_location(
        name, SOURCE_ROOT / "scripts" / filename
    )
    assert specification and specification.loader
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


BUILDER = load_script("prepared_defaults_builder", "build_desktop.py")
CHECKER = load_script("prepared_defaults_checker", "check_release.py")

# This is intentionally independent of the builder and checker declarations.
# Adding a new packaged default must receive an explicit regression-test review.
PUBLIC_DEFAULTS = {
    "config.json": "BACKEND/packaging/config.example.json",
    "ui-preferences.json": "FRONTEND/NEW/config/ui-preferences.json",
    "config/tray-layout.json": "BACKEND/config/tray-layout.json",
    "config/status-symbol-legend.json": "BACKEND/config/status-symbol-legend.json",
    "config/ml-inspection.json": "BACKEND/config/ml-inspection.json",
    "config/ml-inspection-tiled.ini": "BACKEND/config/ml-inspection-tiled.ini",
    "config/classification-inspection.json": "BACKEND/config/classification-inspection.json",
    "halcon/algorithms/DSM_BV.hdev": "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdev",
    "halcon/algorithms/DSM_BV.hdpl": "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdpl",
}


class PreparedDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="prepared-defaults-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = json.loads(
            (SOURCE_ROOT / "NATIVE_MANIFEST.json").read_text(encoding="utf-8")
        )

    def stage(self, operating_system: str, name: str = "normal") -> Path:
        """Copy actual public sources/native bridge; fake only the non-executed sidecar."""
        target_root = self.root / operating_system / name
        desktop = target_root / "DESKTOP"
        platform_name, bridge_name, triple, extension = CHECKER.PLATFORMS[
            operating_system
        ]
        config = json.loads(
            (SOURCE_ROOT / PUBLIC_DEFAULTS["config.json"]).read_text(encoding="utf-8")
        )
        config.update(
            {
                "app_host": "127.0.0.1",
                "frontend_host": "127.0.0.1",
                "frontend_enabled": True,
                "frontend_open_browser": False,
                "auto_create_demo": False,
                "halcon_root": "",
                "halcon_bridge_lib": "halcon/" + bridge_name,
                "halcon_arch": "x64-win64"
                if operating_system == "windows"
                else "x64-linux",
                "halcon_license_file": "halcon/licenses/license.dat",
                "dsm_algo_dir": "halcon/algorithms",
            }
        )
        target_root.mkdir(parents=True)
        generated_config = target_root / "generated-public-config.json"
        generated_config.write_text(json.dumps(config) + "\n", encoding="utf-8")
        with patch.object(BUILDER, "DESKTOP", desktop):
            BUILDER.replace_managed_resource_tree(
                desktop / "src-tauri/resources/defaults",
                BUILDER.public_default_resources(generated_config),
            )
            BUILDER.replace_managed_resource_tree(
                desktop / "src-tauri/resources/native",
                {bridge_name: SOURCE_ROOT / "NATIVE" / platform_name / bridge_name},
            )

        # Only the header validator is under test: these byte strings are not
        # functional executables and must never be invoked as a service.
        header = bytearray(90)
        if operating_system == "windows":
            header[:2] = b"MZ"
            struct.pack_into("<I", header, 60, 64)
            header[64:68] = b"PE\0\0"
            struct.pack_into("<H", header, 68, 0x8664)
        else:
            header[:6] = b"\x7fELF\x02\x01"
            struct.pack_into("<H", header, 18, 62)
        sidecar = desktop / "src-tauri/binaries" / f"lens-service-{triple}{extension}"
        sidecar.parent.mkdir(parents=True)
        sidecar.write_bytes(header)
        worker = desktop / "src-tauri/resources/halcon-worker"
        (worker / "_internal").mkdir(parents=True)
        (worker / ("halcon-worker" + extension)).write_bytes(header)
        (worker / "_internal/python-runtime-fixture").write_bytes(b"not executable")
        preparation = {"sidecar": {"sha256": CHECKER.digest(sidecar)}, "native_worker": {
            name: CHECKER.digest(path) for name, path in CHECKER.regular_files(worker).items()
        }}
        (desktop / "src-tauri/prepare-manifest.json").write_text(
            json.dumps(preparation), encoding="utf-8"
        )
        return target_root

    def check(self, root: Path, operating_system: str):
        with patch.object(CHECKER, "ROOT", root), redirect_stdout(io.StringIO()):
            CHECKER.check_prepared(operating_system, self.manifest)

    def test_builder_and_checker_use_exactly_the_nine_reviewed_public_defaults(self):
        config = self.root / "generated-config.json"
        config.write_text("{}", encoding="utf-8")
        expected = {
            name: SOURCE_ROOT / source for name, source in PUBLIC_DEFAULTS.items()
        }
        expected["config.json"] = config
        self.assertEqual(BUILDER.public_default_resources(config), expected)
        self.assertEqual(CHECKER.DEFAULTS, set(PUBLIC_DEFAULTS))

    def test_both_platforms_accept_all_nine_actual_public_resources(self):
        for operating_system in CHECKER.PLATFORMS:
            with self.subTest(platform=operating_system):
                root = self.stage(operating_system)
                defaults = root / "DESKTOP/src-tauri/resources/defaults"
                files = CHECKER.regular_files(defaults)
                self.assertEqual(set(files), set(PUBLIC_DEFAULTS))
                for name, source in PUBLIC_DEFAULTS.items():
                    if name != "config.json":
                        self.assertEqual(
                            files[name].read_bytes(),
                            (SOURCE_ROOT / source).read_bytes(),
                        )
                self.check(root, operating_system)

    def test_each_ml_default_is_required_on_both_platforms(self):
        for operating_system in CHECKER.PLATFORMS:
            for name in (
                "config/ml-inspection.json",
                "config/classification-inspection.json",
                "config/ml-inspection-tiled.ini",
            ):
                with self.subTest(platform=operating_system, missing=name):
                    root = self.stage(operating_system, Path(name).stem)
                    (root / "DESKTOP/src-tauri/resources/defaults" / name).unlink()
                    with self.assertRaisesRegex(ValueError, "exact public allowlist"):
                        self.check(root, operating_system)

    def test_unreviewed_public_json_cannot_enter_packaged_defaults(self):
        for operating_system in CHECKER.PLATFORMS:
            with self.subTest(platform=operating_system):
                root = self.stage(operating_system)
                extra = root / "DESKTOP/src-tauri/resources/defaults/config/extra.json"
                extra.write_text("{}", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "exact public allowlist"):
                    self.check(root, operating_system)

    def test_private_licence_accounts_and_environment_material_are_rejected(self):
        private_names = (
            "halcon/licenses/license.dat",
            "accounts.sqlite3",
            ".env",
            "config/.env.local",
        )
        for operating_system in CHECKER.PLATFORMS:
            for index, name in enumerate(private_names):
                with self.subTest(platform=operating_system, private=name):
                    self.assertTrue(CHECKER.private_name(name))
                    root = self.stage(operating_system, f"private-{index}")
                    target = root / "DESKTOP/src-tauri/resources/defaults" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(
                        "synthetic forbidden test material", encoding="utf-8"
                    )
                    with self.assertRaisesRegex(ValueError, "exact public allowlist"):
                        self.check(root, operating_system)

    def test_native_bridge_bytes_must_still_match_the_actual_manifest(self):
        for operating_system in CHECKER.PLATFORMS:
            with self.subTest(platform=operating_system):
                root = self.stage(operating_system)
                bridge_name = CHECKER.PLATFORMS[operating_system][1]
                target = root / "DESKTOP/src-tauri/resources/native" / bridge_name
                target.write_bytes(target.read_bytes() + b"synthetic tamper")
                with self.assertRaisesRegex(
                    ValueError, "Prepared HALCON bridge does not match"
                ):
                    self.check(root, operating_system)

    def test_both_algorithm_files_remain_hash_protected(self):
        for operating_system in CHECKER.PLATFORMS:
            for suffix in ("hdev", "hdpl"):
                with self.subTest(platform=operating_system, algorithm=suffix):
                    root = self.stage(operating_system, suffix)
                    target = (
                        root
                        / "DESKTOP/src-tauri/resources/defaults/halcon/algorithms"
                        / f"DSM_BV.{suffix}"
                    )
                    target.write_bytes(target.read_bytes() + b"synthetic tamper")
                    with self.assertRaisesRegex(
                        ValueError, "Prepared algorithm does not match"
                    ):
                        self.check(root, operating_system)

    def test_service_sidecar_remains_hash_protected_after_adding_ml_defaults(self):
        for operating_system in CHECKER.PLATFORMS:
            with self.subTest(platform=operating_system):
                root = self.stage(operating_system)
                _, _, triple, extension = CHECKER.PLATFORMS[operating_system]
                target = (
                    root
                    / "DESKTOP/src-tauri/binaries"
                    / f"lens-service-{triple}{extension}"
                )
                target.write_bytes(target.read_bytes() + b"synthetic tamper")
                with self.assertRaisesRegex(
                    ValueError, "Prepared application sidecar hash mismatch"
                ):
                    self.check(root, operating_system)

    def test_dedicated_worker_is_required_and_hash_protected_on_both_platforms(self):
        for operating_system in CHECKER.PLATFORMS:
            for action in ("remove", "tamper"):
                with self.subTest(platform=operating_system, action=action):
                    root = self.stage(operating_system, action)
                    extension = CHECKER.PLATFORMS[operating_system][3]
                    worker = root / "DESKTOP/src-tauri/resources/halcon-worker" / ("halcon-worker" + extension)
                    if action == "remove":
                        worker.unlink()
                    else:
                        worker.write_bytes(worker.read_bytes() + b"tampered fixture")
                    with self.assertRaisesRegex(ValueError, "dedicated HALCON worker"):
                        self.check(root, operating_system)

    def test_source_inventory_requires_all_public_ml_configuration_files(self):
        required = (
            "FRONTEND/NEW/package.json",
            "FRONTEND/NEW/package-lock.json",
            "FRONTEND/NEW/config/ui-preferences.json",
            "BACKEND/build_portable.py",
            "BACKEND/portable.py",
            "BACKEND/native_worker.py",
            "BACKEND/packaging/HalconWorker.spec",
            "BACKEND/launcher.py",
            "BACKEND/requirements-build.txt",
            "BACKEND/packaging/config.example.json",
            "BACKEND/config/tray-layout.json",
            "BACKEND/config/status-symbol-legend.json",
            "BACKEND/config/ml-inspection.json",
            "BACKEND/config/classification-inspection.json",
            "BACKEND/config/ml-inspection-tiled.ini",
            "DESKTOP/package.json",
            "DESKTOP/src-tauri/tauri.conf.json",
            "DESKTOP/src-tauri/Cargo.toml",
            "NATIVE_MANIFEST.json",
        )
        for missing in (
            "BACKEND/config/ml-inspection.json",
            "BACKEND/config/classification-inspection.json",
            "BACKEND/config/ml-inspection-tiled.ini",
        ):
            with self.subTest(missing=missing):
                root = self.root / Path(missing).name
                for name in required:
                    if name != missing:
                        target = root / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(SOURCE_ROOT / name, target)
                with (
                    patch.object(CHECKER, "ROOT", root),
                    self.assertRaisesRegex(ValueError, Path(missing).name),
                ):
                    CHECKER.check_inventory()
