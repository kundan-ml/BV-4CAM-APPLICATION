"""AppImage packaging must keep separately licensed HALCON runtimes external."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "desktop_packaging", ROOT / "scripts/build_desktop.py"
)
assert SPEC and SPEC.loader
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)


class AppImageEnvironmentTests(unittest.TestCase):
    def environment(self, system, extra=None):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(BUILD, "CACHE", Path(directory)),
            patch.object(BUILD.platform, "system", return_value=system),
            patch.dict(
                os.environ, {"PATH": "original-path", **(extra or {})}, clear=True
            ),
        ):
            return BUILD.clean_environment(Path(directory) / "node")

    def test_linux_excludes_only_external_halcon_runtime_families(self):
        env = self.environment(
            "Linux",
            {
                "HALCONROOT": "/installed-runtime",
                "HALCON_LICENSE_FILE": "/private/license.dat",
            },
        )
        self.assertEqual(
            env["LINUXDEPLOY_EXCLUDED_LIBRARIES"], "libhalcon*.so*;libhdevengine*.so*"
        )
        self.assertEqual(env["APPIMAGE_EXTRACT_AND_RUN"], "1")
        self.assertEqual(env["NO_STRIP"], "true")
        self.assertNotIn("HALCONROOT", env)
        self.assertNotIn("HALCON_LICENSE_FILE", env)

    def test_custom_exclusions_are_preserved_without_duplicates(self):
        env = self.environment(
            "Linux", {"LINUXDEPLOY_EXCLUDED_LIBRARIES": "libexample.so*;libhalcon*.so*"}
        )
        self.assertEqual(
            env["LINUXDEPLOY_EXCLUDED_LIBRARIES"].split(";"),
            ["libexample.so*", "libhalcon*.so*", "libhdevengine*.so*"],
        )

    def test_windows_dependency_and_packaging_environment_is_unchanged(self):
        env = self.environment("Windows")
        self.assertNotIn("LINUXDEPLOY_EXCLUDED_LIBRARIES", env)
        self.assertNotIn("APPIMAGE_EXTRACT_AND_RUN", env)
        self.assertNotIn("NO_STRIP", env)
