"""Deterministic Windows runtime selection without loading any real HALCON DLL."""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import call, patch

from app.engines.windows_halcon_runtime import WindowsHalconRuntime, _module_path


class WindowsHalconRuntimeTests(unittest.TestCase):
    DLL_NAMES = ("halcon.dll", "halconcpp.dll", "hdevenginecpp.dll")

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temporary = self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="windows halcon runtime-")
        )
        # Windows temp paths may use an 8.3 alias (RUNNER~1). The runtime
        # canonicalizes its selected root; fixtures must use the same path
        # representation before comparing loader calls and diagnostics.
        self.directory = Path(temporary).resolve()
        self.root = self.directory / "HALCON-26.05-Progress"
        self.runtime_directory = self.root / "bin" / "x64-win64"
        self.runtime_directory.mkdir(parents=True)
        self.paths = [self.runtime_directory / name for name in self.DLL_NAMES]
        for path in self.paths:
            path.touch()
        self.loaded_paths = {}
        self.handles = {name: object() for name in self.DLL_NAMES}
        self.phases = []
        self.diagnostics = []
        self.module_path = self.stack.enter_context(
            patch(
                "app.engines.windows_halcon_runtime._module_path",
                side_effect=lambda name: self.loaded_paths.get(name.lower()),
            )
        )
        self.loader = self.stack.enter_context(
            patch(
                "app.engines.windows_halcon_runtime.ctypes.CDLL",
                side_effect=self.load_fixture,
            )
        )

    def load_fixture(self, filename, *, winmode):
        path = Path(filename)
        self.loaded_paths[path.name.lower()] = path
        return self.handles[path.name.lower()]

    def runtime(self, architecture="x64-win64"):
        return WindowsHalconRuntime(
            self.root,
            architecture,
            progress=self.phases.append,
            diagnostic=self.diagnostics.append,
        )

    def old_library(self, name):
        path = self.directory / "HALCON-22.11" / "bin" / "x64-win64" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_absolute_runtime_libraries_load_in_dependency_order_with_safe_flags(self):
        runtime = self.runtime()
        runtime.load()

        self.assertEqual(
            self.loader.call_args_list,
            [call(str(path), winmode=0x1100) for path in self.paths],
        )
        self.assertEqual(
            runtime.libraries, [self.handles[name] for name in self.DLL_NAMES]
        )
        self.assertEqual(
            self.phases,
            [
                "loading-halcon-core",
                "loading-halcon-cpp",
                "loading-hdevengine-cpp",
            ],
        )
        for path in self.paths:
            self.assertTrue(
                any(str(path) in message for message in self.diagnostics),
                f"The selected runtime path was not diagnosed: {path}",
            )

    def test_preloaded_old_version_is_rejected_before_loading_any_library(self):
        # Checking all dependencies first prevents partially mixing runtimes,
        # even when only the final HDevEngine DLL is already loaded elsewhere.
        old_path = self.old_library("hdevenginecpp.dll")
        self.loaded_paths["hdevenginecpp.dll"] = old_path

        with self.assertRaises(RuntimeError) as raised:
            self.runtime().load()

        self.loader.assert_not_called()
        self.assertIn(str(old_path), str(raised.exception))
        self.assertIn(str(self.paths[2]), str(raised.exception))
        self.assertEqual(self.phases, [])

    def test_missing_core_is_rejected_before_attempting_to_load_dependencies(self):
        self.paths[0].unlink()

        with self.assertRaises((RuntimeError, FileNotFoundError)) as raised:
            self.runtime().load()

        self.loader.assert_not_called()
        self.assertIn("halcon.dll", str(raised.exception))
        self.assertEqual(self.phases, [])

    def test_missing_final_dependency_is_rejected_before_loading_core(self):
        self.paths[2].unlink()

        with self.assertRaises((RuntimeError, FileNotFoundError)) as raised:
            self.runtime().load()

        self.loader.assert_not_called()
        self.assertIn("hdevenginecpp.dll", str(raised.exception))
        self.assertEqual(self.phases, [])

    def test_dependency_loader_error_is_preserved_and_later_libraries_are_not_loaded(
        self,
    ):
        original = OSError("[WinError 126] fixture dependency could not be found")

        def load_with_missing_dependency(filename, *, winmode):
            if Path(filename).name == "halconcpp.dll":
                raise original
            return self.load_fixture(filename, winmode=winmode)

        self.loader.side_effect = load_with_missing_dependency
        runtime = self.runtime()

        with self.assertRaises(OSError) as raised:
            runtime.load()

        self.assertIs(raised.exception, original)
        self.assertEqual(
            self.loader.call_args_list,
            [call(str(path), winmode=0x1100) for path in self.paths[:2]],
        )
        self.assertEqual(self.phases, ["loading-halcon-core", "loading-halcon-cpp"])
        self.assertEqual(runtime.libraries, [self.handles["halcon.dll"]])

    def test_library_actually_loaded_from_another_root_is_rejected_immediately(self):
        wrong_path = self.old_library("halcon.dll")

        def load_wrong_runtime(filename, *, winmode):
            self.loaded_paths["halcon.dll"] = wrong_path
            return self.handles["halcon.dll"]

        self.loader.side_effect = load_wrong_runtime

        with self.assertRaises(RuntimeError) as raised:
            self.runtime().load()

        self.loader.assert_called_once_with(str(self.paths[0]), winmode=0x1100)
        self.assertIn(str(wrong_path), str(raised.exception))
        self.assertIn(str(self.paths[0]), str(raised.exception))
        self.assertEqual(self.phases, ["loading-halcon-core"])

    def test_matching_preloaded_runtime_is_allowed_and_handles_are_retained(self):
        self.loaded_paths.update(zip(self.DLL_NAMES, self.paths))
        runtime = self.runtime()
        runtime.load()

        self.assertEqual(self.loader.call_count, 3)
        self.assertEqual(
            runtime.libraries, [self.handles[name] for name in self.DLL_NAMES]
        )

    def test_preloaded_alias_of_the_same_file_is_not_a_false_version_conflict(self):
        # Real Windows short/long paths can differ textually. Identity must be
        # checked by the file itself, not by equality of the path strings.
        aliases = self.directory / "same runtime file aliases"
        aliases.mkdir()
        for name, path in zip(self.DLL_NAMES, self.paths):
            alias = aliases / name
            alias.hardlink_to(path)
            self.loaded_paths[name] = alias

        self.runtime().load()

        self.assertEqual(self.loader.call_count, 3)

    def test_unverifiable_loaded_library_fails_closed_before_next_dependency(self):
        self.loader.side_effect = None
        self.loader.return_value = self.handles["halcon.dll"]

        with self.assertRaisesRegex(RuntimeError, "halcon.dll"):
            self.runtime().load()

        self.loader.assert_called_once_with(str(self.paths[0]), winmode=0x1100)
        self.assertEqual(self.phases, ["loading-halcon-core"])

    def test_unsupported_architecture_fails_without_loading_any_library(self):
        for architecture in ("x86sse2-win32", "x64-linux", "", "x64-win64/../other"):
            with self.subTest(architecture=architecture):
                with self.assertRaises((RuntimeError, ValueError)):
                    self.runtime(architecture).load()

        self.loader.assert_not_called()
        self.assertEqual(self.phases, [])


@unittest.skipUnless(os.name == "nt", "Requires the actual Windows DLL loader")
class WindowsModulePathSmokeTests(unittest.TestCase):
    """Exercise real ctypes signatures in Windows CI, without HALCON or a licence."""

    def test_loaded_system_module_returns_an_existing_absolute_path(self):
        path = _module_path("kernel32.dll")
        self.assertIsNotNone(path)
        self.assertTrue(path.is_absolute())
        self.assertTrue(path.is_file())
        self.assertEqual(path.name.lower(), "kernel32.dll")

    def test_unloaded_module_returns_none_without_attempting_to_load_it(self):
        self.assertIsNone(_module_path("bv4cam-not-a-real-library-092e8c74.dll"))
