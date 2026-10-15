"""Clean source export checks, without dependencies, native calls or servers."""
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import export_windows as exporter


class WindowsExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="lens-export-")
        self.root = Path(self.temporary.name)
        self.sources = {"BACKEND": self.root / "backend", "FRONTEND/NEW": self.root / "frontend", "HALCON-EXPORT": self.root / "halcon"}
        for name in exporter.REQUIRED_FILES:
            if name in exporter.WINDOWS_HELPERS:
                path = self.sources["BACKEND"] / "packaging/windows" / name
            else:
                component = next(key for key in self.sources if name.startswith(key + "/"))
                path = self.sources[component] / name[len(component) + 1:]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}" if path.suffix == ".json" else "fixture\n", encoding="utf-8")
        self.output = self.root / "Emage Export With Spaces"

    def tearDown(self):
        self.temporary.cleanup()

    def export(self):
        return exporter.create_export(*self.sources.values(), self.output)

    def test_complete_zip_keeps_sources_preferences_and_algorithm_but_not_private_state(self):
        for component, relative in (
            ("BACKEND", ".env"), ("BACKEND", "storage/application.sqlite3"),
            ("BACKEND", "app/__pycache__/main.pyc"), ("BACKEND", ".git/config"),
            ("FRONTEND/NEW", "node_modules/next/package.json"),
            ("FRONTEND/NEW", ".next-portable/server/app/page.js"),
            ("FRONTEND/NEW", ".env.production"),
            ("HALCON-EXPORT", "build-progress/liblens_halcon_dsm_bridge.so"),
            ("HALCON-EXPORT", "DSM BV 4Cam/storage/logs/system.jsonl"),
            ("HALCON-EXPORT", "DSM BV 4Cam/license.dat"),
        ):
            path = self.sources[component] / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("private artifact", encoding="utf-8")
        route = self.sources["FRONTEND/NEW"] / "src/app/storage/page.tsx"
        route.parent.mkdir(parents=True)
        route.write_text("storage UI route", encoding="utf-8")
        env_template = self.sources["BACKEND"] / "packaging/config.example.env"
        env_template.write_text("APP_PORT=8000\n", encoding="utf-8")
        folder, archive = self.export()
        self.assertTrue((folder / "FRONTEND/NEW/src/app/storage/page.tsx").is_file())
        self.assertTrue((folder / "BACKEND/packaging/windows/Build-Windows.ps1").is_file())
        self.assertTrue((folder / "BACKEND/packaging/windows/Build-Windows.cmd").is_file())
        self.assertTrue((folder / "BACKEND/packaging/config.example.env").is_file())
        self.assertFalse((folder / "BACKEND/.env").exists())
        self.assertFalse((folder / "BACKEND/storage").exists())
        self.assertFalse((folder / "FRONTEND/NEW/node_modules").exists())
        self.assertFalse((folder / "HALCON-EXPORT/DSM BV 4Cam/storage").exists())
        manifest = json.loads((folder / "EXPORT_MANIFEST.json").read_text())
        self.assertFalse(manifest["contains_built_windows_executable"])
        for file in manifest["files"]:
            self.assertEqual(exporter.sha256_file(folder / file["path"]), file["sha256"])
        self.assertEqual((folder / "Build-Windows.cmd").read_bytes(), b"fixture\r\n")
        with zipfile.ZipFile(archive) as zipped:
            self.assertIsNone(zipped.testzip())
            self.assertIn(folder.name + "/HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdpl", zipped.namelist())
        self.assertEqual(archive.with_name(archive.name + ".sha256").read_text().split()[0], exporter.sha256_file(archive))

    def test_never_overwrites_an_existing_export(self):
        self.output.mkdir()
        (self.output / "user.txt").write_text("keep")
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual((self.output / "user.txt").read_text(), "keep")

    def test_rejects_output_inside_source(self):
        self.output = self.sources["BACKEND"] / "export"
        with self.assertRaisesRegex(ValueError, "outside"):
            self.export()
        self.assertFalse(self.output.exists())

    def test_missing_required_source_is_reported(self):
        (self.sources["HALCON-EXPORT"] / "DSM BV 4Cam/DSM_BV.hdpl").unlink()
        with self.assertRaisesRegex(ValueError, "DSM_BV.hdpl"):
            self.export()

    def test_external_file_symlink_cannot_leak_into_export(self):
        source = self.sources["BACKEND"] / "app/private.json"
        secret = self.root / "secret.json"
        secret.write_text("private")
        try:
            source.symlink_to(secret)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.export()


if __name__ == "__main__":
    unittest.main()
