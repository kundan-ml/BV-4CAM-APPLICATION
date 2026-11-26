"""Portable worker transport checks never require a HALCON SDK or licence."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app.engines.halcon_bootstrap_check import run_bootstrap_check

_BACKEND = Path(__file__).resolve().parents[1]


class HalconBootstrapCheckTests(unittest.TestCase):
    def test_source_entrypoint_checks_real_worker_without_sdk_or_private_config(self):
        with tempfile.TemporaryDirectory(
            prefix="bootstrap-check-cli-test-"
        ) as temporary:
            root = Path(temporary).resolve()
            private = root / "private-data"
            private.mkdir()
            marker = private / "preserve.txt"
            marker.write_text("private fixture must not be read or replaced")
            environment = dict(os.environ)
            environment.update(
                LENS_DATA_DIR=str(private),
                STORAGE_ROOT=str(private / "storage"),
                LENS_CONFIG_FILE=str(private / "missing-config.json"),
                LENS_ENV_FILE=str(private / "missing-config.env"),
                HALCON_ROOT=str(root / "missing-runtime"),
                HALCONROOT=str(root / "other-missing-runtime"),
                HALCON_BRIDGE_LIB=str(private / "missing-private-bridge.dll"),
                HALCON_LICENSE_FILE=str(private / "private-licence.dat"),
                HALCON_ARCH="invalid-inherited-arch",
                HALCONARCH="invalid-other-arch",
                HALCON_STARTUP_TIMEOUT_S="invalid-inherited-timeout",
                DSM_ALGO_DIR=str(private / "missing-algorithm"),
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(_BACKEND / "portable.py"),
                    "--check-worker-bootstrap",
                ],
                cwd=_BACKEND,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                json.loads(result.stdout),
                {
                    "worker_bootstrap": "ready",
                    "halcon_ready": False,
                    "inspection_executed": False,
                },
            )
            self.assertNotIn("Lens Inspection ready:", result.stdout + result.stderr)
            self.assertEqual(list(private.iterdir()), [marker])
            self.assertEqual(
                marker.read_text(), "private fixture must not be read or replaced"
            )

    def test_unexpected_failure_is_not_misreported_as_bootstrap_or_halcon_ready(self):
        from app.core.config import settings
        from app.engines.halcon_process import HalconWorkerBridge

        previous_environment = dict(os.environ)
        previous_configuration = settings.model_dump()

        def fail_before_native(worker, library):
            worker._lock = threading.RLock()
            worker._process = worker._pipe = None
            worker._startup_stage = "worker-started"
            raise RuntimeError("unexpected bootstrap fixture error")

        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(HalconWorkerBridge, "__init__", fail_before_native),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            self.assertEqual(run_bootstrap_check(), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("stage=worker-started", errors.getvalue())
        self.assertIn("unexpected bootstrap fixture error", errors.getvalue())
        self.assertEqual(dict(os.environ), previous_environment)
        self.assertEqual(settings.model_dump(), previous_configuration)

    def test_success_restores_existing_process_configuration_and_environment(self):
        from app.core.config import settings

        previous_environment = dict(os.environ)
        previous_configuration = settings.model_dump()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(run_bootstrap_check(), 0)
        self.assertEqual(json.loads(output.getvalue())["worker_bootstrap"], "ready")
        self.assertEqual(dict(os.environ), previous_environment)
        self.assertEqual(settings.model_dump(), previous_configuration)

    def test_matching_error_at_wrong_stage_does_not_pass(self):
        from app.engines.halcon_process import HalconWorkerBridge

        def fail_before_adapter(worker, library):
            worker._lock = threading.RLock()
            worker._process = worker._pipe = None
            worker._startup_stage = "worker-started"
            raise RuntimeError(f"HALCON bridge library does not exist: {library}")

        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(HalconWorkerBridge, "__init__", fail_before_adapter),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            self.assertEqual(run_bootstrap_check(), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("unexpected stage", errors.getvalue())
