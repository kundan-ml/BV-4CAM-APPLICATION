"""HALCON child environment isolation without loading native libraries."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import launcher


class HalconRuntimeEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="halcon-runtime-environment-")
        )
        self.root = Path(temporary).resolve()
        self.data = self.root / "data"
        self.runtime = self.root / "selected-runtime"
        self.bridge = self.root / "bridge" / "lens_halcon_dsm_bridge.dll"
        self.bridge.parent.mkdir()
        (self.data / "halcon").mkdir(parents=True)
        self.config = SimpleNamespace(
            halcon_arch="",
            halcon_root_path=self.runtime,
            halcon_bridge_path=self.bridge,
            license_path=self.root / "authorised.dat",
            algorithm_path=self.root / "algorithms",
        )
        self.stack.enter_context(
            patch.object(launcher, "data_directory", return_value=self.data)
        )

    def environment(self, platform: str, inherited: dict[str, str]) -> dict[str, str]:
        # Patch this module's os reference, not global os.name: real Path and
        # tempfile must retain the host platform's filesystem implementation.
        platform_os = SimpleNamespace(
            name=platform, pathsep=";" if platform == "nt" else ":"
        )
        with (
            patch.object(launcher, "os", platform_os),
            patch.object(
                launcher,
                "clean_child_environment",
                side_effect=lambda: dict(inherited),
            ),
        ):
            return launcher.backend_environment(self.config)

    def runtime_directories(self, architecture: str) -> tuple[Path, Path]:
        binary = self.runtime / "bin" / architecture
        libraries = self.runtime / "lib" / architecture
        binary.mkdir(parents=True)
        libraries.mkdir(parents=True)
        return binary, libraries

    def test_windows_selected_runtime_wins_without_changing_parent_environment(self):
        binary, libraries = self.runtime_directories("x64-win64")
        inherited = {
            "HALCON_ROOT": "old-halcon-root",
            "HALCONROOT": "different-old-halcon-root",
            "HALCONARCH": "x86sse2-win32",
            "PATH": r"C:\old-halcon\bin;C:\Windows\System32;C:\pylon\bin",
            "UNRELATED_SDK": "preserved",
        }
        before = dict(inherited)

        child = self.environment("nt", inherited)

        self.assertEqual(child["HALCON_ROOT"], str(self.runtime))
        self.assertEqual(child["HALCONROOT"], str(self.runtime))
        self.assertEqual(child["HALCONARCH"], "x64-win64")
        self.assertEqual(
            child["PATH"].split(";")[:5],
            [
                str(binary),
                str(self.bridge.parent),
                str(self.data / "halcon"),
                str(self.data),
                str(libraries),
            ],
        )
        self.assertEqual(child["PATH"].split(";").count(str(binary)), 1)
        self.assertTrue(child["PATH"].endswith(inherited["PATH"]))
        self.assertEqual(child["UNRELATED_SDK"], "preserved")
        self.assertEqual(child["HALCON_LICENSE_FILE"], str(self.config.license_path))
        self.assertEqual(child["DSM_ALGO_DIR"], str(self.config.algorithm_path))
        self.assertEqual(child["LENS_MANAGED_CHILD"], "1")
        self.assertEqual(inherited, before)

    def test_explicit_application_architecture_is_preserved(self):
        self.config.halcon_arch = " x64-win64 "
        binary, _ = self.runtime_directories("x64-win64")

        child = self.environment("nt", {"HALCONARCH": "x64-linux"})

        self.assertEqual(child["HALCONARCH"], "x64-win64")
        self.assertEqual(child["PATH"].split(";")[0], str(binary))

    def test_linux_search_order_and_unrelated_paths_are_preserved(self):
        binary, libraries = self.runtime_directories("x64-linux")
        inherited = {
            "HALCONARCH": "x64-win64",
            "LD_LIBRARY_PATH": "/unrelated/sdk:/another/sdk",
            "PATH": "/usr/bin:/bin",
        }

        child = self.environment("posix", inherited)

        self.assertEqual(child["HALCONARCH"], "x64-linux")
        self.assertEqual(child["HALCON_ROOT"], str(self.runtime))
        self.assertEqual(child["HALCONROOT"], str(self.runtime))
        self.assertEqual(
            child["LD_LIBRARY_PATH"],
            ":".join(
                [
                    str(self.bridge.parent),
                    str(self.data / "halcon"),
                    str(self.data),
                    str(libraries),
                    str(binary),
                    "/unrelated/sdk",
                    "/another/sdk",
                ]
            ),
        )
        self.assertEqual(child["PATH"], inherited["PATH"])

    def test_nonexistent_runtime_directories_are_not_added_to_search_path(self):
        child = self.environment("nt", {"PATH": r"C:\Windows\System32"})

        self.assertEqual(
            child["PATH"].split(";"),
            [
                str(self.bridge.parent),
                str(self.data / "halcon"),
                str(self.data),
                r"C:\Windows\System32",
            ],
        )


if __name__ == "__main__":
    unittest.main()
