"""Early frozen-worker tracing is bounded, optional and independent of settings."""

import os
import subprocess
import sys
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

from app.core.process_bootstrap import record_worker_bootstrap

MODULE = "app.core.process_bootstrap"
BACKEND = Path(__file__).resolve().parents[1]


class ProcessBootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="process-bootstrap-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {"LENS_DATA_DIR": str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_log_contains_only_bounded_process_metadata_not_arguments_or_licence(self):
        private = "fixture-private-value-" + "x" * 10000
        with (
            patch.dict(os.environ, {"HALCON_LICENSE_FILE": private}),
            patch.object(sys, "argv", ["portable.py", "--password", private]),
            patch.object(Path, "read_text", side_effect=AssertionError("No reads")),
            patch(
                f"{MODULE}.RotatingFileHandler", wraps=RotatingFileHandler
            ) as factory,
        ):
            record_worker_bootstrap("python-entry")
            record_worker_bootstrap("entering-freeze-support")
        output = (self.root / "logs/process-bootstrap.log").read_text(encoding="utf-8")
        self.assertIn(f"pid={os.getpid()}; stage=python-entry", output)
        self.assertIn("stage=entering-freeze-support", output)
        self.assertNotIn("fixture-private-value", output)
        self.assertNotIn("--password", output)
        self.assertNotIn("portable.py", output)
        self.assertLess(len(output), 512)
        for call in factory.call_args_list:
            self.assertEqual(call.kwargs["maxBytes"], 1_000_000)
            self.assertEqual(call.kwargs["backupCount"], 1)

    def test_unknown_stage_is_rejected_without_creating_logs(self):
        with self.assertRaisesRegex(
            ValueError, "Unknown frozen worker bootstrap stage"
        ):
            record_worker_bootstrap("fixture-untrusted-stage")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_missing_or_relative_data_directory_does_not_create_any_log(self):
        for value in ("", "relative-owned-fixture"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"LENS_DATA_DIR": value}),
                patch(f"{MODULE}.RotatingFileHandler") as handler,
                patch.object(Path, "mkdir") as mkdir,
            ):
                record_worker_bootstrap("python-entry")
                handler.assert_not_called()
                mkdir.assert_not_called()

    def test_read_only_or_unavailable_logging_cannot_prevent_worker_start(self):
        for target in (f"{MODULE}.RotatingFileHandler", f"{MODULE}.Path.mkdir"):
            with (
                self.subTest(target=target),
                patch(target, side_effect=PermissionError),
            ):
                record_worker_bootstrap("python-entry")

    def test_frozen_entry_records_both_stages_before_freeze_support_without_app_imports(
        self,
    ):
        code = r"""
import importlib.abc, os, runpy, sys, types
from pathlib import Path
class ForbiddenImports(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name in {"launcher", "app.core.config", "app.engines.native_halcon"}:
            raise AssertionError("Premature application import: " + name)
sys.meta_path.insert(0, ForbiddenImports())
def freeze_support():
    output = (Path(os.environ["LENS_DATA_DIR"]) / "logs/process-bootstrap.log").read_text()
    assert output.index("stage=python-entry") < output.index("stage=entering-freeze-support")
    assert "fixture-password-do-not-log" not in output
    raise SystemExit(37)
sys.modules["multiprocessing"] = types.SimpleNamespace(freeze_support=freeze_support)
sys.frozen = True
sys.argv = ["portable.py", "--multiprocessing-fork", "fixture-password-do-not-log"]
try:
    runpy.run_path("portable.py", run_name="__main__")
except SystemExit as error:
    assert error.code == 37, error.code
else:
    raise AssertionError("The simulated frozen worker did not divert startup")
"""
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("LENS_", "HALCON"))
        }
        environment["LENS_DATA_DIR"] = str(self.root)
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=BACKEND,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
