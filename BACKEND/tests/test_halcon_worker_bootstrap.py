"""Spawn-target import isolation: no HALCON, machine settings or licence required."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

# Each scenario gets a genuinely fresh module cache. The full suite imports
# settings/native adapters elsewhere, so sys.modules assertions in this test
# process alone would miss a pre-target dependency regression.
PROBE = r"""
import importlib.abc
import inspect
import json
import sys
import types
from multiprocessing.reduction import ForkingPickler

scenario = sys.argv[1]
messages = []
events = []
calls = []
blocked = ("app.core.config", "app.engines.native_halcon", "pydantic", "pydantic_settings")

class ImportBoundary(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + ".") for name in blocked):
            events.append({"import": fullname, "messages": list(messages)})
            raise ImportError("fixture blocked import: " + fullname)

boundary = ImportBoundary()
sys.meta_path.insert(0, boundary)
from app.engines import halcon_worker

class Connection:
    closed = False
    def send_bytes(self, encoded):
        messages.append(json.loads(encoded.decode("utf-8")))
    def recv_bytes(self, maximum):
        raise EOFError()
    def close(self):
        self.closed = True

connection = Connection()
configuration = {
    "halcon_root": "",
    "halcon_license_file": "",
    "halcon_arch": "",
    "dsm_algo_dir": "",
}
if scenario != "import-hygiene":
    # This in-process worker has no multiprocessing parent. Avoid creating an
    # unnecessary watcher thread; the existing real-spawn tests cover its life.
    halcon_worker._watch_parent = lambda: None

if scenario in {"native-import-failure", "custom-factory"}:
    fake_config = types.ModuleType("app.core.config")
    fake_config.settings = types.SimpleNamespace()
    sys.modules["app.core.config"] = fake_config

if scenario == "import-hygiene":
    serialized = bytes(ForkingPickler.dumps((halcon_worker._worker, None)))
    result = {
        "events": events,
        "foreign_modules": [name for name in sys.modules if any(
            name == prefix or name.startswith(prefix + ".") for prefix in blocked
        )],
        "default_factory_is_none": inspect.signature(halcon_worker._worker).parameters["factory"].default is None,
        "serializes_native_adapter": b"native_halcon" in serialized,
        "serializes_supervisor": b"halcon_process" in serialized,
    }
else:
    class FixtureBridge:
        version = "fixture-custom-factory"
        def __init__(self, library):
            calls.append({"library": library, "messages": list(messages)})
        def inspect_lens(self, images):
            raise AssertionError("No inspection was requested")
    factory = FixtureBridge if scenario == "custom-factory" else None
    halcon_worker._worker(connection, "fixture-not-a-native-library", configuration, factory)
    result = {
        "messages": messages,
        "closed": connection.closed,
        "events": events,
        "calls": calls,
    }
    if scenario == "custom-factory":
        result["configuration"] = vars(fake_config.settings)

print(json.dumps(result))
"""


class HalconWorkerBootstrapTests(unittest.TestCase):
    def probe(self, scenario):
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("LENS_", "HALCON"))
            and key.upper() != "DSM_ALGO_DIR"
        }
        with tempfile.TemporaryDirectory(prefix="halcon-bootstrap-test-") as temporary:
            environment.update(LENS_DATA_DIR=temporary, STORAGE_ROOT=temporary)
            completed = subprocess.run(
                [sys.executable, "-c", PROBE, scenario],
                cwd=BACKEND,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
                check=False,
            )
        self.assertEqual(
            completed.returncode,
            0,
            f"Fresh bootstrap probe failed ({scenario}):\n"
            f"stdout: {completed.stdout}\nstderr: {completed.stderr}",
        )
        return json.loads(completed.stdout.strip().splitlines()[-1])

    def test_fresh_spawn_target_import_has_no_config_native_or_pydantic_dependency(
        self,
    ):
        result = self.probe("import-hygiene")
        self.assertEqual(result["events"], [])
        self.assertEqual(result["foreign_modules"], [])
        self.assertTrue(result["default_factory_is_none"])
        self.assertFalse(result["serializes_native_adapter"])
        self.assertFalse(result["serializes_supervisor"])

    def test_worker_acknowledges_start_before_importing_runtime_settings(self):
        result = self.probe("config-import-failure")
        self.assertEqual(result["messages"][0], {"stage": "worker-started"})
        self.assertEqual(result["events"][0]["import"], "app.core.config")
        self.assertIn(
            {"stage": "importing-runtime-config"},
            result["events"][0]["messages"],
        )
        self.assertIn(
            "fixture blocked import: app.core.config",
            result["messages"][-1]["error"],
        )
        self.assertFalse(any(message.get("ready") for message in result["messages"]))
        self.assertTrue(result["closed"])

    def test_native_adapter_import_failure_is_reported_after_first_ack_not_false_ready(
        self,
    ):
        result = self.probe("native-import-failure")
        self.assertEqual(result["messages"][0], {"stage": "worker-started"})
        native_import = next(
            event
            for event in result["events"]
            if event["import"] == "app.engines.native_halcon"
        )
        self.assertIn({"stage": "importing-native-adapter"}, native_import["messages"])
        self.assertIn(
            "fixture blocked import: app.engines.native_halcon",
            result["messages"][-1]["error"],
        )
        self.assertFalse(any(message.get("ready") for message in result["messages"]))
        self.assertTrue(result["closed"])

    def test_explicit_fixture_factory_does_not_import_native_adapter_or_inspect(self):
        result = self.probe("custom-factory")
        self.assertEqual(result["events"], [])
        self.assertEqual(result["messages"][0], {"stage": "worker-started"})
        self.assertEqual(
            result["messages"][-1],
            {"ready": True, "version": "fixture-custom-factory"},
        )
        self.assertEqual(len(result["calls"]), 1)
        self.assertEqual(result["calls"][0]["library"], "fixture-not-a-native-library")
        self.assertIn(
            {"stage": "initializing-native-bridge"},
            result["calls"][0]["messages"],
        )
        self.assertEqual(
            result["configuration"],
            {
                "halcon_root": "",
                "halcon_license_file": "",
                "halcon_arch": "",
                "dsm_algo_dir": "",
            },
        )
        self.assertTrue(result["closed"])


if __name__ == "__main__":
    unittest.main()
