"""Dependency installation must not recursively launch desktop packaging."""
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class DesktopInstallTests(unittest.TestCase):
    def test_install_has_no_automatic_packaging_lifecycle(self):
        package = json.loads((ROOT / "DESKTOP/package.json").read_text(encoding="utf-8"))
        lifecycle = {"preinstall", "install", "postinstall", "prepublish",
                     "preprepare", "prepare", "postprepare", "dependencies"}
        self.assertFalse(lifecycle.intersection(package["scripts"]),
                         "npm ci must only install tooling, never re-enter build_desktop.py")
        self.assertEqual(package["scripts"]["desktop:prepare"],
                         "python ../scripts/build_desktop.py --prepare-only")
        self.assertEqual(package["scripts"]["build"], "python ../scripts/build_desktop.py")
