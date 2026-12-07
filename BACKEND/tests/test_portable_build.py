"""Packaging checks: native compatibility, secrets and preserved machine data."""
import argparse
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build_portable as builder


class PortableBuildTests(unittest.TestCase):
    def make_frontend(self, root: Path, system: str = "linux", arch: str = "x64") -> Path:
        frontend = root / "frontend-source"
        dist = frontend / builder.FRONTEND_DIST_DIR
        standalone = dist / "standalone"
        standalone.mkdir(parents=True)
        (standalone / "server.js").write_text("console.log('fixture');", encoding="utf-8")
        (standalone / ".env.local").write_text("PASSWORD=secret", encoding="utf-8")
        (standalone / "storage").mkdir()
        (standalone / "storage" / "results.json").write_text("history", encoding="utf-8")
        (standalone / "node_modules").mkdir()
        (standalone / "node_modules" / "LICENSE").write_text("dependency notice", encoding="utf-8")
        (standalone / "node_modules" / "@next" / "env").mkdir(parents=True)
        (standalone / "node_modules" / "@next" / "env" / "index.js").write_text("required runtime env package", encoding="utf-8")
        (standalone / ".next-portable" / "server" / "app" / "storage").mkdir(parents=True)
        (standalone / ".next-portable" / "server" / "app" / "storage" / "page.js").write_text("storage UI route", encoding="utf-8")
        (standalone / ".next-portable" / "cache").mkdir()
        (standalone / ".next-portable" / "cache" / "unused.bin").write_bytes(b"build cache")
        (dist / "static").mkdir()
        (dist / "static" / "app.js").write_text("client fixture", encoding="utf-8")
        (dist / "portable-build.json").write_text(json.dumps({"platform": system, "arch": arch, "dist_dir": builder.FRONTEND_DIST_DIR}), encoding="utf-8")
        (frontend / "public").mkdir()
        (frontend / "public" / "logo.svg").write_text("<svg/>", encoding="utf-8")
        (frontend / "config").mkdir()
        (frontend / "config" / "ui-preferences.json").write_text('{"theme":"graphite"}', encoding="utf-8")
        return frontend

    def make_backend(self, root: Path) -> Path:
        backend = root / "backend-source"
        (backend / "config").mkdir(parents=True)
        for filename in builder.DEFAULT_FILES:
            (backend / "config" / filename).write_text("{}", encoding="utf-8")
        (backend / "packaging").mkdir()
        (backend / "packaging" / "config.example.json").write_text('{"app_port":8000}', encoding="utf-8")
        (backend / builder.MANUAL_FILENAME).write_bytes(b"%PDF-fixture")
        (backend / "portable.py").write_text("# entry fixture", encoding="utf-8")
        for filename in builder.ML_WORKER_FILES:
            path = backend / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# isolated ML resource fixture", encoding="utf-8")
        (backend / "PORTABLE_DEPLOYMENT.md").write_text("Fixture documentation", encoding="utf-8")
        return backend

    def test_rejects_cross_platform_build(self):
        with patch.object(builder.platform, "system", return_value="Linux"):
            with self.assertRaisesRegex(ValueError, "Cannot build windows"):
                builder.check_target("windows")

    def test_rejects_node_architecture_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Path(directory) / "node"
            node.touch()
            result = subprocess.CompletedProcess([], 0, '{"platform":"linux","arch":"arm64","version":"v22.1.0"}', "")
            with patch.object(builder, "native_platform", return_value="linux"), patch.object(builder.platform, "machine", return_value="x86_64"), patch.object(builder.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(ValueError, "Node must match"):
                    builder.inspect_node(node)

    def test_portable_build_environment_overrides_developer_api_url(self):
        with patch.dict(os.environ, {"NEXT_PUBLIC_API_URL": "http://private-machine:8000/api/v1"}):
            environment = builder.frontend_build_env(Path("/runtime/node"))
        self.assertEqual(environment["NEXT_PUBLIC_API_URL"], "http://127.0.0.1:8000/api/v1")
        self.assertEqual(environment["LENS_PORTABLE_BUILD"], "1")
        self.assertEqual(environment["NEXT_DIST_DIR"], ".next-portable")

    def test_rejects_32_bit_python_with_64_bit_node_on_windows_host(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Path(directory) / "node.exe"
            node.touch()
            result = subprocess.CompletedProcess([], 0, '{"platform":"win32","arch":"x64","version":"v22.1.0"}', "")
            with patch.object(builder, "native_platform", return_value="windows"), patch.object(builder.platform, "machine", return_value="AMD64"), patch.object(builder.struct, "calcsize", return_value=4), patch.object(builder.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(ValueError, "Python interpreter is 32-bit"):
                    builder.inspect_node(node)

    def test_rejects_reused_frontend_built_for_another_platform(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(builder, "native_platform", return_value="linux"):
            frontend = self.make_frontend(Path(directory), system="windows")
            with self.assertRaisesRegex(ValueError, "another platform"):
                builder.validate_frontend(frontend, {"arch": "x64"})

    def test_requires_manifest_before_reusing_standalone(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(builder, "native_platform", return_value="linux"):
            frontend = self.make_frontend(Path(directory))
            (frontend / builder.FRONTEND_DIST_DIR / "portable-build.json").unlink()
            with self.assertRaisesRegex(ValueError, "no native portable build manifest"):
                builder.validate_frontend(frontend, {"arch": "x64"})

    def test_stage_contains_server_static_public_node_and_defaults_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(builder, "native_platform", return_value="linux"):
            root = Path(directory)
            frontend = self.make_frontend(root)
            backend = self.make_backend(root)
            node = root / "native-node"
            node.write_bytes(b"node executable fixture")
            stage = root / "stage"
            with patch.object(builder, "BACKEND_DIR", backend):
                builder.stage_resources(frontend, node, {"arch": "x64"}, stage)
            self.assertTrue((stage / "frontend" / "server.js").is_file())
            self.assertTrue((stage / "frontend" / ".next-portable" / "static" / "app.js").is_file())
            self.assertTrue((stage / "frontend" / "public" / "logo.svg").is_file())
            self.assertTrue((stage / "frontend" / "config" / "ui-preferences.json").is_file())
            self.assertTrue((stage / "node" / "node").is_file())
            self.assertTrue((stage / "resources" / "backend" / builder.MANUAL_FILENAME).is_file())
            self.assertTrue((stage / "frontend" / "node_modules" / "LICENSE").is_file())
            self.assertTrue((stage / "frontend" / "node_modules" / "@next" / "env" / "index.js").is_file())
            self.assertTrue((stage / "frontend" / ".next-portable" / "server" / "app" / "storage" / "page.js").is_file())
            self.assertFalse((stage / "frontend" / ".env.local").exists())
            self.assertFalse((stage / "frontend" / "storage").exists())
            self.assertFalse((stage / "frontend" / ".next-portable" / "cache").exists())

    @unittest.skipIf(os.name == "nt", "Symlink creation requires additional Windows privileges")
    def test_rejects_symlink_to_resources_outside_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            secret = root / "private.json"
            secret.write_text('{"password":"do not bundle"}', encoding="utf-8")
            (source / "innocent.json").symlink_to(secret)
            with self.assertRaisesRegex(ValueError, "outside the bundle source"):
                builder.copy_application_tree(source, root / "stage")

    def test_seed_data_preserves_settings_history_and_excludes_algorithm_license(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backend = self.make_backend(root)
            frontend = self.make_frontend(root)
            output = root / "output"
            (output / "data" / "storage").mkdir(parents=True)
            config = output / "data" / "config.json"
            config.write_text('{"app_port":8123}', encoding="utf-8")
            history = output / "data" / "storage" / "results.json"
            history.write_text("existing history", encoding="utf-8")
            algorithms = root / "algorithm-source"
            algorithms.mkdir()
            (algorithms / "DSM_BV.hdev").write_text("algorithm", encoding="utf-8")
            (algorithms / "DSM_BV.hdpl").write_text("procedures", encoding="utf-8")
            (algorithms / "license.dat").write_text("private license", encoding="utf-8")
            (algorithms / ".env").write_text("secret", encoding="utf-8")
            with patch.object(builder, "BACKEND_DIR", backend):
                builder.seed_data(output, frontend, algorithms)
            self.assertEqual(config.read_text(encoding="utf-8"), '{"app_port":8123}')
            self.assertEqual(history.read_text(encoding="utf-8"), "existing history")
            self.assertTrue((output / "data" / "ui-preferences.json").is_file())
            self.assertTrue((output / "data" / "halcon" / "algorithms" / "DSM_BV.hdev").is_file())
            self.assertFalse((output / "data" / "halcon" / "algorithms" / "license.dat").exists())
            self.assertFalse((output / "data" / "halcon" / "algorithms" / ".env").exists())

    def test_onedir_rebuild_preserves_existing_machine_data(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(builder, "native_platform", return_value="linux"):
            root = Path(directory)
            backend = self.make_backend(root)
            frontend = self.make_frontend(root)
            node = root / "node"
            node.touch()
            output = root / "distribution"
            package = output / "LensInspection"
            (package / "data").mkdir(parents=True)
            config = package / "data" / "config.json"
            config.write_text('{"app_port":8999}', encoding="utf-8")
            args = argparse.Namespace(target="linux", frontend=frontend, node=node, algorithm_dir=None, output=output, skip_frontend=True, onedir=True)

            def fake_pyinstaller(command, **kwargs):
                name = "halcon-worker" if command[-1].endswith("HalconWorker.spec") else "LensInspection"
                generated = Path(command[command.index("--distpath") + 1]) / name
                self.assertNotEqual(generated, package)
                generated.mkdir(parents=True)
                (generated / name).write_bytes(b"new launcher")
                return subprocess.CompletedProcess(command, 0)

            with patch.object(builder, "BACKEND_DIR", backend), patch.object(builder, "inspect_node", return_value={"arch": "x64", "platform": "linux", "version": "v22.1.0"}), patch.object(builder.importlib.util, "find_spec", return_value=object()), patch.object(builder.subprocess, "run", side_effect=fake_pyinstaller), patch.object(builder.subprocess, "check_output", side_effect=subprocess.CalledProcessError(128, ["git"])):
                executable = builder.build(args)
            self.assertEqual(executable.read_bytes(), b"new launcher")
            self.assertEqual(config.read_text(encoding="utf-8"), '{"app_port":8999}')
            self.assertTrue((package / "halcon-worker/halcon-worker").is_file())
            self.assertEqual(json.loads((package / "build-manifest.json").read_text(encoding="utf-8"))["mode"], "onedir")

    def test_seed_preserves_env_only_configuration_without_adding_json(self):
        for env_filename in ("config.env", ".env"):
            with self.subTest(env_filename=env_filename), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                backend = self.make_backend(root)
                frontend = self.make_frontend(root)
                output = root / "output"
                (output / "data").mkdir(parents=True)
                configured_env = output / "data" / env_filename
                configured_env.write_text("APP_PORT=8123\n", encoding="utf-8")
                with patch.object(builder, "BACKEND_DIR", backend):
                    builder.seed_data(output, frontend, None)
                self.assertFalse((output / "data" / "config.json").exists())
                self.assertEqual(configured_env.read_text(encoding="utf-8"), "APP_PORT=8123\n")
                self.assertTrue((output / "data" / "ui-preferences.json").is_file())


if __name__ == "__main__":
    unittest.main()
