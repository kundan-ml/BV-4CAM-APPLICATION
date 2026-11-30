"""Installed worker selection is explicit, scoped and never a service fallback."""

import os
import sys
import tempfile
import unittest
from multiprocessing.spawn import get_preparation_data
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core import native_worker_launch as launch
from app.core.frozen_worker_imports import FrozenWorkerImports, preserve_worker_imports


class NativeWorkerLaunchTests(unittest.TestCase):
    def test_worker_resolves_its_own_bundle_after_spawn_replaces_sys_path(self):
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "meta_path", list(sys.meta_path)),
            patch.object(sys, "path", ["worker-bundle"]),
        ):
            preserve_worker_imports()
            resolver = sys.meta_path[0]
            self.assertIsInstance(resolver, FrozenWorkerImports)
            sys.path[:] = ["parent-service-bundle"]
            with patch("app.core.frozen_worker_imports.PathFinder.find_spec") as find:
                resolver.find_spec("pydantic")
                find.assert_called_once_with("pydantic", ("worker-bundle",), None)
                find.reset_mock()
                self.assertIsNone(
                    resolver.find_spec("pydantic.fields", ["package-path"])
                )
                find.assert_not_called()

    def test_source_entry_does_not_install_frozen_import_resolver(self):
        with (
            patch.object(sys, "frozen", False, create=True),
            patch.object(sys, "meta_path", list(sys.meta_path)),
        ):
            original = list(sys.meta_path)
            preserve_worker_imports()
            self.assertEqual(sys.meta_path, original)

    def test_source_mode_does_not_change_python_or_require_helper(self):
        with (
            patch.object(sys, "frozen", False, create=True),
            patch.object(launch.multiprocessing, "set_executable") as select,
        ):
            with launch.native_worker_launch() as path:
                self.assertIsNone(path)
            select.assert_not_called()

    def test_frozen_installation_requires_complete_helper_not_service_fallback(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(sys, "frozen", True, create=True),
            patch.dict(os.environ, {"LENS_NATIVE_WORKER_DIR": temporary}),
        ):
            with self.assertRaisesRegex(RuntimeError, "complete new application"):
                launch.worker_executable()

    def test_relative_worker_override_is_rejected(self):
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.dict(os.environ, {"LENS_NATIVE_WORKER_DIR": "relative"}),
        ):
            with self.assertRaisesRegex(RuntimeError, "absolute installation path"):
                launch.worker_executable()

    def test_default_helper_is_beside_service_and_does_not_depend_on_cwd(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "executable", str(Path(temporary) / "service.exe")),
            patch.dict(os.environ, {}, clear=True),
        ):
            folder = Path(temporary) / "halcon-worker"
            folder.mkdir()
            expected = folder / (
                "halcon-worker.exe" if os.name == "nt" else "halcon-worker"
            )
            expected.touch()
            self.assertEqual(launch.worker_executable(), expected)

    def test_interpreter_is_restored_after_success_and_failed_spawn(self):
        for fail in (False, True):
            with (
                self.subTest(fail=fail),
                patch.object(
                    launch,
                    "worker_executable",
                    return_value=Path("/installation/worker"),
                ),
                patch.object(launch, "os", SimpleNamespace(name="posix")),
                patch.object(launch, "get_executable", return_value=b"original-python"),
                patch.object(launch.multiprocessing, "set_executable") as select,
            ):
                try:
                    metadata = dict(vars(launch.__main__))
                    with launch.native_worker_launch() as path:
                        self.assertEqual(path, Path("/installation/worker"))
                        preparation = get_preparation_data("worker-fixture")
                        self.assertNotIn("init_main_from_path", preparation)
                        self.assertNotIn("init_main_from_name", preparation)
                        if fail:
                            raise OSError("fixture start failure")
                except OSError:
                    self.assertTrue(fail)
                self.assertEqual(select.call_args_list[0].args, (str(path),))
                self.assertEqual(select.call_args_list[-1].args, (b"original-python",))
                for key in ("__file__", "__spec__"):
                    self.assertEqual(
                        getattr(launch.__main__, key, None), metadata.get(key)
                    )

    def test_windows_dll_search_and_stdin_are_cleared_then_restored(self):
        def read_directory(size, buffer):
            buffer.value = "original-service-bundle"
            return len(buffer.value)

        kernel = SimpleNamespace(
            GetDllDirectoryW=Mock(side_effect=read_directory),
            SetDllDirectoryW=Mock(return_value=1),
            GetStdHandle=Mock(return_value=123456),
            SetStdHandle=Mock(return_value=1),
        )
        with (
            patch.object(launch, "worker_executable", return_value=Path("/worker")),
            patch.object(launch, "os", SimpleNamespace(name="nt")),
            patch.object(launch.ctypes, "WinDLL", return_value=kernel, create=True),
            patch.object(launch.multiprocessing, "set_executable"),
        ):
            with self.assertRaisesRegex(OSError, "fixture start failure"):
                with launch.native_worker_launch():
                    self.assertEqual(kernel.SetDllDirectoryW.call_args.args, (None,))
                    self.assertEqual(kernel.SetStdHandle.call_args.args, (-10, None))
                    raise OSError("fixture start failure")
            self.assertEqual(
                kernel.SetDllDirectoryW.call_args.args, ("original-service-bundle",)
            )
            kernel.GetStdHandle.assert_called_once_with(-10)
            self.assertEqual(kernel.SetStdHandle.call_args.args, (-10, 123456))
