"""Validate frozen bootstrap build gating without executing any native binary."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import ANY, patch

_ROOT = Path(__file__).resolve().parents[2]
_SPECIFICATION = importlib.util.spec_from_file_location(
    "packaged_worker_check_builder", _ROOT / "scripts" / "build_desktop.py"
)
assert _SPECIFICATION and _SPECIFICATION.loader
BUILDER = importlib.util.module_from_spec(_SPECIFICATION)
_SPECIFICATION.loader.exec_module(BUILDER)

_SUCCESS = {
    "worker_bootstrap": "ready",
    "halcon_ready": False,
    "inspection_executed": False,
}


class PackagedWorkerCheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="packaged-worker-gate-test-")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.executable = self.directory / "actual-sidecar.exe"
        self.environment = {"PATH": "preserved-native-runtime-path", "CI": "true"}

    def invoke(self):
        with redirect_stdout(io.StringIO()):
            BUILDER.check_packaged_worker(self.executable, self.environment)

    def test_exact_success_runs_actual_sidecar_flag_in_native_build_environment(self):
        result = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(_SUCCESS), stderr=""
        )
        def verify_stdin(*args, stdin, **kwargs):
            if os.name == "nt":
                self.assertTrue(stat.S_ISFIFO(os.fstat(stdin).st_mode))
            else:
                self.assertIsNone(stdin)
            return result

        with patch.object(BUILDER.subprocess, "run", side_effect=verify_stdin) as run:
            self.invoke()
        run.assert_called_once_with(
            [str(self.executable), "--check-worker-bootstrap"],
            cwd=BUILDER.ROOT,
            env=self.environment,
            stdin=ANY,
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertIs(run.call_args.kwargs["env"], self.environment)
        self.assertFalse(self.executable.exists())

    def test_nonzero_exit_retains_actionable_stdout_and_stderr(self):
        failure = subprocess.CalledProcessError(
            1,
            [str(self.executable), "--check-worker-bootstrap"],
            output="bootstrap probe reached Python",
            stderr="stage=importing-native-adapter; fixture error",
        )
        with (
            patch.object(BUILDER.subprocess, "run", side_effect=failure),
            self.assertRaisesRegex(ValueError, "bootstrap failed") as raised,
        ):
            self.invoke()
        self.assertIn(
            "stage=importing-native-adapter; fixture error", str(raised.exception)
        )
        self.assertIn("bootstrap probe reached Python", str(raised.exception))
        self.assertIs(raised.exception.__cause__, failure)

    def test_packaged_probe_timeout_is_a_build_failure_not_a_halcon_success(self):
        failure = subprocess.TimeoutExpired(
            [str(self.executable), "--check-worker-bootstrap"], 90
        )
        with (
            patch.object(BUILDER.subprocess, "run", side_effect=failure),
            self.assertRaisesRegex(ValueError, "90 seconds") as raised,
        ):
            self.invoke()
        self.assertIs(raised.exception.__cause__, failure)

    def test_malformed_json_is_rejected(self):
        for output in ("", "not-json", "Starting service\n" + json.dumps(_SUCCESS)):
            with self.subTest(output=output):
                result = subprocess.CompletedProcess([], 0, stdout=output, stderr="")
                with (
                    patch.object(BUILDER.subprocess, "run", return_value=result),
                    self.assertRaisesRegex(ValueError, "invalid diagnostics"),
                ):
                    self.invoke()

    def test_fake_readiness_inspection_or_incomplete_payloads_are_rejected(self):
        payloads = (
            {**_SUCCESS, "halcon_ready": True},
            {**_SUCCESS, "inspection_executed": True},
            {**_SUCCESS, "worker_bootstrap": "not-ready"},
            {**_SUCCESS, "extra": "unexpected-contract-field"},
            {"worker_bootstrap": "ready"},
            [],
            None,
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                result = subprocess.CompletedProcess(
                    [], 0, stdout=json.dumps(payload), stderr=""
                )
                with (
                    patch.object(BUILDER.subprocess, "run", return_value=result),
                    self.assertRaisesRegex(
                        ValueError, "did not prove isolated startup"
                    ),
                ):
                    self.invoke()

    def test_false_values_must_be_json_booleans_not_numbers_or_strings(self):
        for key in ("halcon_ready", "inspection_executed"):
            for value in (0, "false", None):
                with self.subTest(key=key, value=value):
                    result = subprocess.CompletedProcess(
                        [], 0, stdout=json.dumps({**_SUCCESS, key: value}), stderr=""
                    )
                    with (
                        patch.object(BUILDER.subprocess, "run", return_value=result),
                        self.assertRaisesRegex(
                            ValueError, "did not prove isolated startup"
                        ),
                    ):
                        self.invoke()
