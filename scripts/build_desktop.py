#!/usr/bin/env python3
"""Build the existing Next/FastAPI application as a native Tauri desktop package."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import venv
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "BACKEND"
FRONTEND = ROOT / "FRONTEND" / "NEW"
DESKTOP = ROOT / "DESKTOP"
CACHE = ROOT / "build-cache"
TARGETS = {
    "windows": ("windows-x64", "x86_64-pc-windows-msvc", "lens_halcon_dsm_bridge.dll", ".exe"),
    "linux": ("linux-x64", "x86_64-unknown-linux-gnu", "liblens_halcon_dsm_bridge.so", ""),
}


def run(arguments: list[str], cwd: Path, env: dict[str, str]) -> None:
    print("+ " + " ".join(arguments), flush=True)
    subprocess.run(arguments, cwd=cwd, env=env, check=True)


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def check_packaged_worker(executable: Path, env: dict[str, str]) -> None:
    """Test the actual frozen child on each native CI host, without a licence.

    Source-only tests cannot detect Windows bootloader/unpickling failures.
    A missing bridge must be rejected by the real worker, never reported ready.
    """
    print("Checking packaged HALCON worker bootstrap (no inference)...", flush=True)
    try:
        with ExitStack() as handles:
            stdin = None
            if os.name == "nt":
                # Reproduce the desktop backend's open shutdown pipe. The
                # frozen probe reads it while launching the dedicated worker.
                stdin, writer = os.pipe()
                handles.callback(os.close, stdin)
                handles.callback(os.close, writer)
            result = subprocess.run(
                [str(executable), "--check-worker-bootstrap"],
                cwd=ROOT, env=env, stdin=stdin, check=True, capture_output=True, text=True, timeout=90,
            )
    except subprocess.CalledProcessError as error:
        details = ((error.stderr or "") + "\n" + (error.stdout or ""))[-4096:]
        raise ValueError(f"Packaged worker bootstrap failed: {details}") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("Packaged worker bootstrap did not finish within 90 seconds") from error
    expected = {"worker_bootstrap": "ready", "halcon_ready": False, "inspection_executed": False}
    try:
        payload = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise ValueError("Packaged worker bootstrap returned invalid diagnostics") from error
    if (
        not isinstance(payload, dict) or payload != expected
        or payload.get("halcon_ready") is not False
        or payload.get("inspection_executed") is not False
    ):
        raise ValueError("Packaged worker bootstrap did not prove isolated startup without inference")
    print("PASS: packaged worker reached native adapter and rejected the absent bridge", flush=True)


def find_npm(node: Path) -> Path:
    candidates = [node.parent / "node_modules/npm/bin/npm-cli.js", node.parent.parent / "lib/node_modules/npm/bin/npm-cli.js"]
    command = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if command:
        executable = Path(command).resolve()
        candidates.extend((executable, executable.parent / "node_modules/npm/bin/npm-cli.js"))
    for candidate in candidates:
        if candidate.is_file() and candidate.suffix == ".js":
            return candidate
    raise ValueError("npm-cli.js was not found; install the official native Node.js distribution including npm")


def clean_environment(node: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.upper().startswith(("LENS_", "HALCON")) or key.upper() in {"BACKEND_API_URL", "DSM_ALGO_DIR"}:
            env.pop(key)
    temporary = CACHE / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    env.update({"TMPDIR": str(temporary), "TEMP": str(temporary), "TMP": str(temporary),
                "NEXT_TELEMETRY_DISABLED": "1", "CI": "true"})
    env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")
    if platform.system().lower() == "linux":
        # The bridge is a runtime-loaded plugin, not permission to redistribute
        # HALCON. CI has no licensed runtime; linuxdeploy must leave its .so
        # dependencies external, including when the build PC has HALCON installed.
        exclusions = env.get("LINUXDEPLOY_EXCLUDED_LIBRARIES", "").split(";")
        env["LINUXDEPLOY_EXCLUDED_LIBRARIES"] = ";".join(dict.fromkeys(
            item for item in [*exclusions, "libhalcon*.so*", "libhdevengine*.so*"] if item
        ))
        env["NO_STRIP"] = "true"
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    return env


def build_python(skip_dependencies: bool, env: dict[str, str]) -> Path:
    if skip_dependencies:
        interpreter = Path(sys.executable)
    else:
        directory = CACHE / "venv" / platform.system().lower()
        interpreter = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not interpreter.is_file():
            venv.create(directory, with_pip=True)
        run([str(interpreter), "-m", "pip", "install", "-r", str(BACKEND / "requirements-build.txt")], ROOT, env)
    run([str(interpreter), "-c", "import PyInstaller; print('PyInstaller', PyInstaller.__version__)"], ROOT, env)
    return interpreter


def replace_managed_resource_tree(directory: Path, files: dict[str, Path]) -> None:
    """Replace only generated, task-owned resources; never operate on deployment data."""
    resources = DESKTOP / "src-tauri" / "resources"
    if directory.parent != resources or directory.name not in {"defaults", "native", "halcon-worker"} or directory.is_symlink():
        raise ValueError(f"Refusing an unexpected generated resource directory: {directory}")
    if directory.exists():
        if any(path.is_symlink() for path in directory.rglob("*")):
            raise ValueError("Generated resource directory contains a symlink; inspect it before rebuilding")
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    for name, source in files.items():
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Expected a regular release resource: {source}")
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def public_default_resources(config_file: Path) -> dict[str, Path]:
    """Explicit public inputs only; never collect a workstation's data folder.

    Keep the independent check_release allowlist in sync. Regression tests stage
    these exact inputs through the prepared-resource checker on both platforms.
    """
    return {
        "config.json": config_file,
        "ui-preferences.json": FRONTEND / "config/ui-preferences.json",
        "config/tray-layout.json": BACKEND / "config/tray-layout.json",
        "config/status-symbol-legend.json": BACKEND / "config/status-symbol-legend.json",
        "config/ml-inspection.json": BACKEND / "config/ml-inspection.json",
        "config/ml-inspection-tiled.ini": BACKEND / "config/ml-inspection-tiled.ini",
        "config/classification-inspection.json": BACKEND / "config/classification-inspection.json",
        "halcon/algorithms/DSM_BV.hdev": ROOT / "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdev",
        "halcon/algorithms/DSM_BV.hdpl": ROOT / "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdpl",
    }


def build(args: argparse.Namespace) -> None:
    operating_system = platform.system().lower()
    if operating_system not in TARGETS or platform.machine().lower() not in {"amd64", "x86_64"} or struct.calcsize("P") != 8:
        raise ValueError("Build on native Windows x64 or Linux x64; cross-compiling and ARM are not supported")
    if args.target and args.target != operating_system:
        raise ValueError("The requested target differs from this build host; run the build on that target OS")
    if sys.version_info[:2] not in {(3, 12), (3, 13)}:
        raise ValueError("Use native 64-bit Python 3.12 or 3.13, matching requirements-build.txt")
    platform_name, triple, bridge_name, extension = TARGETS[operating_system]
    rust = subprocess.run(["rustc", "-vV"], check=True, capture_output=True, text=True).stdout
    host = next((line.partition(":")[2].strip() for line in rust.splitlines() if line.startswith("host:")), "")
    if host != triple:
        raise ValueError(f"Use the native Rust {triple} toolchain, not {host or 'an unknown host'}")
    node_option = args.node or shutil.which("node")
    if not node_option:
        raise ValueError("Install native Node.js 22 x64, or supply --node with its executable path")
    node = Path(node_option).resolve()
    node_info = json.loads(subprocess.run([str(node), "-p", "JSON.stringify({version:process.versions.node,platform:process.platform,arch:process.arch})"], check=True, capture_output=True, text=True).stdout)
    expected_node_platform = "win32" if operating_system == "windows" else "linux"
    if node_info["platform"] != expected_node_platform or node_info["arch"] != "x64" or int(node_info["version"].split(".")[0]) < 22:
        raise ValueError("Use Node.js 22 or newer x64 built for this operating system")
    npm = find_npm(node)
    env = clean_environment(node)
    custom_target = env.get("CARGO_TARGET_DIR")
    if custom_target and not Path(custom_target).is_absolute():
        raise ValueError("Use an absolute CARGO_TARGET_DIR so Cargo and installer validation share the same output path")
    cargo_target = Path(custom_target) if custom_target else DESKTOP / "src-tauri/target"
    run([sys.executable, str(ROOT / "scripts/check_release.py")], ROOT, env)
    interpreter = build_python(args.skip_dependencies, env)
    if not args.skip_dependencies:
        run([str(node), str(npm), "ci"], FRONTEND, env)
        run([str(node), str(npm), "ci"], DESKTOP, env)
    CACHE.mkdir(parents=True, exist_ok=True)
    # Packaged output is verified in the Tauri staging tree. A Windows deletion
    # still pending in this disposable tree must not invalidate that output.
    with tempfile.TemporaryDirectory(
        prefix=f"service-{platform_name}-", dir=CACHE, ignore_cleanup_errors=os.name == "nt",
    ) as temporary:
        output = Path(temporary) / "application"
        command = [str(interpreter), str(BACKEND / "build_portable.py"), "--target", operating_system,
                   "--frontend", str(FRONTEND), "--node", str(node), "--output", str(output)]
        if args.skip_frontend:
            command.append("--skip-frontend")
        run(command, BACKEND, env)
        executable = output / ("LensInspection" + extension)
        if not executable.is_file():
            raise ValueError("Portable build did not produce the expected native one-file service")
        binaries = DESKTOP / "src-tauri" / "binaries"
        binaries.mkdir(parents=True, exist_ok=True)
        sidecar = binaries / f"lens-service-{triple}{extension}"
        shutil.copy2(executable, sidecar)
        if os.name != "nt":
            sidecar.chmod(0o755)
        worker_directory = DESKTOP / "src-tauri/resources/halcon-worker"
        worker_source = output / "halcon-worker"
        if not (worker_source / ("halcon-worker" + extension)).is_file():
            raise ValueError("Portable build did not produce its dedicated native worker")
        replace_managed_resource_tree(worker_directory, {
            path.relative_to(worker_source).as_posix(): path
            for path in worker_source.rglob("*") if path.is_file()
        })
        check_packaged_worker(sidecar, {**env, "LENS_NATIVE_WORKER_DIR": str(worker_directory)})

    config = json.loads((BACKEND / "packaging/config.example.json").read_text(encoding="utf-8"))
    config.update({"app_host": "127.0.0.1", "frontend_host": "127.0.0.1", "frontend_enabled": True,
                   "frontend_open_browser": False, "auto_create_demo": False, "halcon_root": "",
                   "halcon_bridge_lib": "halcon/" + bridge_name,
                   "halcon_arch": "x64-win64" if operating_system == "windows" else "x64-linux",
                   "halcon_license_file": "halcon/licenses/license.dat", "dsm_algo_dir": "halcon/algorithms"})
    with tempfile.TemporaryDirectory(prefix="public-defaults-", dir=CACHE) as temporary:
        config_file = Path(temporary) / "config.json"
        config_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        replace_managed_resource_tree(
            DESKTOP / "src-tauri/resources/defaults", public_default_resources(config_file)
        )
    replace_managed_resource_tree(DESKTOP / "src-tauri/resources/native", {
        bridge_name: ROOT / "NATIVE" / platform_name / bridge_name,
    })
    preparation = {"schema_version": 1, "built_at": datetime.now(timezone.utc).isoformat(),
                   "platform": platform_name, "target_triple": triple, "node_version": node_info["version"],
                   "python_version": platform.python_version(), "native_inference_executed": False,
                   "private_licence_included": False,
                   "sidecar": {"path": sidecar.relative_to(ROOT).as_posix(), "sha256": digest(sidecar)},
                   "native_worker": {path.relative_to(worker_directory).as_posix(): digest(path)
                                     for path in worker_directory.rglob("*") if path.is_file()}}
    (DESKTOP / "src-tauri/prepare-manifest.json").write_text(json.dumps(preparation, indent=2) + "\n", encoding="utf-8")
    run([sys.executable, str(ROOT / "scripts/check_release.py"), "--prepared", "--platform", operating_system], ROOT, env)
    if args.prepare_only:
        print(f"Prepared: {sidecar}\nTauri installer compilation was skipped; no finished desktop installer is claimed.")
        return
    command = [str(node), str(npm), "run", "tauri", "--", "build"]
    if operating_system == "linux":
        # Otherwise Tauri replaces linuxdeploy's actionable error with only
        # 'failed to run linuxdeploy'. Keep its diagnostics in the Actions log.
        command.append("--verbose")
    if args.no_bundle:
        command.append("--no-bundle")
    else:
        command.extend(("--bundles", "nsis" if operating_system == "windows" else "deb,appimage"))
    run(command, DESKTOP, env)
    if args.no_bundle:
        print(f"Built native desktop executable under {cargo_target / 'release'}.\nInstaller bundling was intentionally skipped.")
        return
    bundle_dir = cargo_target / "release/bundle"
    run([sys.executable, str(ROOT / "scripts/check_release.py"), "--prepared", "--platform", operating_system,
         "--artifact-dir", str(bundle_dir), "--bundles-only"], ROOT, env)
    print(f"Built unsigned desktop packages: {bundle_dir}\nInstall matching HALCON and configure a valid runtime licence before inspection.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    output_mode = parser.add_mutually_exclusive_group()
    output_mode.add_argument("--prepare-only", action="store_true", help="Build/stage the full application service but skip Tauri installer compilation")
    output_mode.add_argument("--no-bundle", action="store_true", help="Build the native desktop executable but skip installer packaging")
    parser.add_argument("--skip-frontend", action="store_true", help="Reuse an existing native portable Next build; build_portable.py validates it")
    parser.add_argument("--skip-dependencies", action="store_true", help="Use this Python's already-installed build dependencies and existing npm ci installs")
    parser.add_argument("--node", help="Full path to native Node.js 22+ x64 executable")
    parser.add_argument("--target", choices=tuple(TARGETS), help="Optional native platform assertion; cannot cross-compile")
    args = parser.parse_args()
    try:
        build(args)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"DESKTOP BUILD FAILED: {error}", file=sys.stderr)
        print("Existing deployment data/licences/history were not replaced.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
