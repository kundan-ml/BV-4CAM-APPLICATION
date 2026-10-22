"""Finished installer checks exclude generated intermediates, never private archives."""
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

_SPEC = importlib.util.spec_from_file_location("release_checks", Path(__file__).resolve().parents[2] / "scripts/check_release.py")
assert _SPEC and _SPEC.loader
CHECKS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(CHECKS)


class ReleaseArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="release-artifacts-")
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)

    def check(self, **options):
        with redirect_stdout(io.StringIO()):
            CHECKS.check_artifacts(self.root, **options)

    def test_bundle_allowlist_skips_only_intermediates(self):
        intermediate = self.root / "appimage/example.AppDir/var/cache/private.db"
        intermediate.parent.mkdir(parents=True)
        intermediate.write_bytes(b"test build intermediate")
        installer = self.root / "nsis/example-setup.exe"
        installer.parent.mkdir()
        installer.write_bytes(b"test installer")
        self.check(bundles_only=True)
        with self.assertRaisesRegex(ValueError, "Private file"):
            self.check()

    def test_appimage_must_not_capture_a_build_pc_halcon_runtime(self):
        library = self.root / "appimage/example.AppDir/usr/lib/libhalconcpp.so.26.05.0"
        library.parent.mkdir(parents=True)
        library.write_bytes(b"test forbidden runtime placeholder")
        with self.assertRaisesRegex(ValueError, "HALCON runtime must remain"):
            CHECKS.check_external_halcon_runtime(self.root)

    def test_appimage_may_include_the_real_bridge_without_runtime_libraries(self):
        library = self.root / "appimage/example.AppDir/usr/lib/native/liblens_halcon_dsm_bridge.so"
        library.parent.mkdir(parents=True)
        library.write_bytes(b"test bridge placeholder")
        CHECKS.check_external_halcon_runtime(self.root)

    def test_arbitrary_files_are_not_mistaken_for_installers(self):
        (self.root / "random.exe").write_bytes(b"not an allowlisted installer")
        with self.assertRaisesRegex(ValueError, "No build artifacts"):
            self.check(bundles_only=True)

    def test_platform_requires_its_actual_installer_formats(self):
        target = self.root / "nsis/example-setup.exe"
        target.parent.mkdir()
        target.write_bytes(b"test installer")
        self.check(bundles_only=True, operating_system="windows")
        with self.assertRaisesRegex(ValueError, "Required linux installer"):
            self.check(bundles_only=True, operating_system="linux")

    def test_private_installer_zip_members_are_still_rejected(self):
        target = self.root / "nsis/example-setup.exe"
        target.parent.mkdir()
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("halcon/licenses/license.dat", "fake test licence")
        with self.assertRaisesRegex(ValueError, "private or unsafe"):
            self.check(bundles_only=True)

    def test_full_archive_scan_still_rejects_account_databases(self):
        with zipfile.ZipFile(self.root / "portable.zip", "w") as archive:
            archive.writestr("portable/data/storage/application.sqlite3", "fake test database")
        with self.assertRaisesRegex(ValueError, "private or unsafe"):
            self.check()
