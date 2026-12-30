"""Build the local backend and Next.js UI into a native portable launcher.

Only immutable application resources are bundled. Machine configuration,
HALCON binaries/licenses, inspection history and runtime state stay in data/.
This module uses only the Python standard library so --help works before build
dependencies have been installed.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
DEFAULT_FRONTEND_DIR = BACKEND_DIR.parent / "FRONTEND" / "NEW"
FRONTEND_DIST_DIR = ".next-portable"
APP_NAME = "LensInspection"
DEFAULT_FILES = ("status-symbol-legend.json", "tray-layout.json", "ml-inspection.json", "classification-inspection.json", "ml-inspection-tiled.ini")
ML_WORKER_FILES = (
    "ml_worker.py", "app/__init__.py", "app/core/__init__.py",
    "app/core/runtime_paths.py", "app/engines/__init__.py",
    "app/engines/ml_config.py", "app/engines/yolov8.py", "app/engines/ml_process.py",
    "app/engines/classification_config.py", "app/engines/classification.py",
    "app/engines/available_channels.py",
)
MANUAL_FILENAME = "Oklin3-Handbuch_V8.0_en.pdf"
ALGORITHM_EXTENSIONS = frozenset({".hdev", ".hdvp", ".hdpl"})
EXCLUDED_PARTS = frozenset({".git", ".cache", "__pycache__"})
MUTABLE_ROOTS = frozenset({"storage", "uploads", "logs", "env"})


def native_platform() -> str:
    system = platform.system().lower()
    if system not in {"windows", "linux"}:
        raise ValueError("Portable builds currently support Windows and Linux only.")
    return system


def normalized_arch(machine: str) -> str:
    aliases = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "i386": "ia32", "i686": "ia32", "x86": "ia32", "armv7l": "arm"}
    return aliases.get(machine.lower(), machine.lower())


def check_target(target: str | None) -> str:
    current = native_platform()
    if target and target != current:
        raise ValueError(f"Cannot build {target} on {current}. Build on the target operating system with matching Python, Node and HALCON binaries.")
    return current


def inspect_node(node: Path) -> dict[str, str]:
    if not node.is_file():
        raise FileNotFoundError(f"Node executable does not exist: {node}")
    result = subprocess.run(
        [str(node), "-p", "JSON.stringify({version:process.version,platform:process.platform,arch:process.arch})"],
        check=True, capture_output=True, text=True,
    )
    details = json.loads(result.stdout)
    expected_platform = "win32" if native_platform() == "windows" else "linux"
    expected_arch = normalized_arch(platform.machine())
    if details.get("platform") != expected_platform or details.get("arch") != expected_arch:
        raise ValueError(f"Node must match this Python build host ({expected_platform}/{expected_arch}); got {details.get('platform')}/{details.get('arch')}.")
    python_bits = struct.calcsize("P") * 8
    node_bits = 64 if details["arch"] in {"x64", "arm64", "ppc64", "s390x", "riscv64"} else 32
    if node_bits != python_bits:
        raise ValueError(f"Node is {node_bits}-bit but this Python interpreter is {python_bits}-bit. Install matching Python and Node before building.")
    return details


def npm_cli_path(node: Path) -> Path:
    """Run npm with the chosen Node executable, including on Windows."""
    candidates = [
        node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js",
        node.parent.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",
    ]
    installed_npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if installed_npm:
        resolved = Path(installed_npm).resolve()
        if resolved.name == "npm-cli.js":
            candidates.insert(0, resolved)
        candidates.append(resolved.parent / "node_modules" / "npm" / "bin" / "npm-cli.js")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Cannot find npm-cli.js. Install the official Node distribution including npm on the build machine.")


def frontend_build_env(node: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "LENS_PORTABLE_BUILD": "1",
        "NEXT_DIST_DIR": FRONTEND_DIST_DIR,
        "NEXT_PUBLIC_API_URL": "http://127.0.0.1:8000/api/v1",
        "NEXT_TELEMETRY_DISABLED": "1",
        "NODE_ENV": "production",
    })
    env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")
    return env


def build_frontend(frontend: Path, node: Path, node_details: dict[str, str]) -> None:
    if not (frontend / "package.json").is_file():
        raise FileNotFoundError(f"Frontend package.json not found: {frontend}")
    if not (frontend / "node_modules" / "next").is_dir():
        raise FileNotFoundError(f"Install frontend dependencies first: cd {frontend} and run npm ci.")
    subprocess.run(
        [str(node), str(npm_cli_path(node)), "run", "build"],
        cwd=frontend, env=frontend_build_env(node), check=True,
    )
    manifest = frontend / FRONTEND_DIST_DIR / "portable-build.json"
    manifest.write_text(json.dumps({"platform": native_platform(), "arch": node_details["arch"], "node_version": node_details["version"], "dist_dir": FRONTEND_DIST_DIR}, indent=2) + "\n", encoding="utf-8")


def validate_frontend(frontend: Path, node_details: dict[str, str]) -> Path:
    dist = frontend / FRONTEND_DIST_DIR
    manifest_path = dist / "portable-build.json"
    if not manifest_path.is_file():
        raise ValueError("The frontend has no native portable build manifest. Run once without --skip-frontend.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("platform") != native_platform() or manifest.get("arch") != node_details["arch"] or manifest.get("dist_dir") != FRONTEND_DIST_DIR:
        raise ValueError("The frontend was built for another platform/architecture or dist directory; rebuild without --skip-frontend.")
    standalone = dist / "standalone"
    if not (standalone / "server.js").is_file():
        raise FileNotFoundError(f"Missing {standalone / 'server.js'}. Enable Next standalone output with outputFileTracingRoot pointing at the frontend project.")
    if not (dist / "static").is_dir():
        raise FileNotFoundError(f"Missing frontend static assets: {dist / 'static'}")
    return standalone


def excluded_resource(relative: Path) -> bool:
    parts = relative.parts
    if not parts:
        return False
    if parts[0] in MUTABLE_ROOTS:
        return True
    if any(part in EXCLUDED_PARTS or part.startswith(".env") for part in parts):
        return True
    # Names such as app/storage and node_modules/@next/env are runtime code.
    # Only Next's build cache is expendable; do not exclude those routes/libs.
    return any(part == "cache" and index > 0 and parts[index - 1].startswith(".next") for index, part in enumerate(parts))


def copy_application_tree(source: Path, destination: Path) -> None:
    """Copy traced files without private env, caches or mutable application data."""
    source_root = source.resolve()

    def ignore(directory: str, names: list[str]) -> list[str]:
        ignored = []
        for name in names:
            candidate = Path(directory) / name
            if excluded_resource(candidate.relative_to(source)):
                ignored.append(name)
            elif candidate.is_symlink() and not candidate.resolve().is_relative_to(source_root):
                raise ValueError(f"Refusing resource symlink outside the bundle source: {candidate}")
        return ignored

    shutil.copytree(source, destination, dirs_exist_ok=True, ignore=ignore)


def stage_resources(frontend: Path, node: Path, node_details: dict[str, str], stage: Path) -> None:
    standalone = validate_frontend(frontend, node_details)
    staged_frontend = stage / "frontend"
    copy_application_tree(standalone, staged_frontend)
    copy_application_tree(frontend / FRONTEND_DIST_DIR / "static", staged_frontend / FRONTEND_DIST_DIR / "static")
    if (frontend / "public").is_dir():
        copy_application_tree(frontend / "public", staged_frontend / "public")
    preferences = frontend / "config" / "ui-preferences.json"
    if preferences.is_file():
        (staged_frontend / "config").mkdir(exist_ok=True)
        shutil.copy2(preferences, staged_frontend / "config" / preferences.name)
    (staged_frontend / "bundle-manifest.json").write_text(json.dumps({"platform": native_platform(), "arch": node_details["arch"], "dist_dir": FRONTEND_DIST_DIR, "server": "server.js"}, indent=2) + "\n", encoding="utf-8")
    node_dir = stage / "node"
    node_dir.mkdir()
    shutil.copy2(node, node_dir / ("node.exe" if native_platform() == "windows" else "node"))
    # Official Node archives include their public third-party license notices.
    for notice in (node.parent / "LICENSE", node.parent.parent / "LICENSE"):
        if notice.is_file():
            shutil.copy2(notice, node_dir / "LICENSE")
            break
    resources = stage / "resources" / "backend"
    (resources / "config").mkdir(parents=True)
    for filename in DEFAULT_FILES:
        shutil.copy2(BACKEND_DIR / "config" / filename, resources / "config" / filename)
    # A configured external ML Python needs only these small source adapters,
    # not the private model weights, HALCON SDK or the entire backend service.
    for filename in ML_WORKER_FILES:
        target = resources / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(BACKEND_DIR / filename, target)
    manual = BACKEND_DIR / MANUAL_FILENAME
    if manual.is_file():
        shutil.copy2(manual, resources / MANUAL_FILENAME)
    shutil.copy2(BACKEND_DIR / "packaging" / "config.example.json", resources / "config.example.json")


def seed_file(source: Path, target: Path) -> None:
    """Create editable defaults without overwriting an existing deployment."""
    if source.is_file() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as destination, source.open("rb") as original:
            shutil.copyfileobj(original, destination)


def seed_data(package_root: Path, frontend: Path, algorithm_dir: Path | None) -> None:
    data = package_root / "data"
    data.mkdir(parents=True, exist_ok=True)
    if not any((data / filename).is_file() for filename in ("config.env", ".env")):
        seed_file(BACKEND_DIR / "packaging" / "config.example.json", data / "config.json")
    for filename in DEFAULT_FILES:
        seed_file(BACKEND_DIR / "config" / filename, data / "config" / filename)
    seed_file(frontend / "config" / "ui-preferences.json", data / "ui-preferences.json")
    for directory in ("halcon", "halcon/algorithms", "halcon/licenses", "logs"):
        (data / directory).mkdir(exist_ok=True)
    if algorithm_dir:
        if not algorithm_dir.is_dir():
            raise FileNotFoundError(f"Algorithm directory does not exist: {algorithm_dir}")
        algorithm_root = algorithm_dir.resolve()
        for source in algorithm_dir.rglob("*"):
            relative = source.relative_to(algorithm_dir)
            if source.suffix.lower() in ALGORITHM_EXTENSIONS and source.is_file() and not excluded_resource(relative):
                if not source.resolve().is_relative_to(algorithm_root):
                    raise ValueError(f"Refusing algorithm symlink outside the supplied directory: {source}")
                seed_file(source, data / "halcon" / "algorithms" / relative)


def build(args: argparse.Namespace) -> Path:
    target = check_target(args.target)
    frontend = args.frontend.resolve()
    node_option = str(args.node) if args.node else shutil.which("node")
    if not node_option:
        raise FileNotFoundError("Node is required on the build machine. Install Node or pass --node /path/to/node.")
    node = Path(node_option).expanduser().resolve()
    node_details = inspect_node(node)
    if args.algorithm_dir and not args.algorithm_dir.is_dir():
        raise FileNotFoundError(f"Algorithm directory does not exist: {args.algorithm_dir}")
    if importlib.util.find_spec("PyInstaller") is None:
        raise ValueError("Install the build dependencies first: python -m pip install -r requirements-build.txt")
    output = args.output.resolve() if args.output else BACKEND_DIR / "dist" / f"portable-{target}-{node_details['arch']}"
    if not args.skip_frontend:
        build_frontend(frontend, node, node_details)
    validate_frontend(frontend, node_details)
    if not (BACKEND_DIR / "portable.py").is_file():
        raise FileNotFoundError("Missing portable.py launcher entry point.")
    configured_work_root = os.environ.get("BV4CAM_PORTABLE_BUILD_DIR")
    work_root = (
        Path(configured_work_root).expanduser().resolve()
        if configured_work_root
        else BACKEND_DIR / "build" / "portable"
    )
    work_root.mkdir(parents=True, exist_ok=True)
    package_root = output / APP_NAME if args.onedir else output
    executable_name = APP_NAME + ".exe" if target == "windows" else APP_NAME
    # Windows can briefly report a scratch directory as nonempty after file deletion.
    # Its output has already been copied when cleanup runs.
    with tempfile.TemporaryDirectory(
        prefix="bundle-", dir=work_root, ignore_cleanup_errors=os.name == "nt",
    ) as temporary:
        stage = Path(temporary) / "stage"
        stage_resources(frontend, node, node_details, stage)
        manifest = {}
        package = frontend / "package.json"
        if package.is_file():
            manifest["application_version"] = json.loads(package.read_text(encoding="utf-8")).get("version")
        try:
            revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=BACKEND_DIR, text=True, stderr=subprocess.DEVNULL).strip()
            modified = subprocess.check_output(["git", "status", "--porcelain", "--", ":/", ":(exclude,top)FRONTEND/NEW/next-env.d.ts"], cwd=BACKEND_DIR, text=True, stderr=subprocess.DEVNULL)
            manifest["working_tree"] = "modified" if modified.strip() else "clean"
        except (OSError, subprocess.CalledProcessError):
            revision = None
        if revision and len(revision) == 40 and all(ch in "0123456789abcdef" for ch in revision):
            manifest["source_revision"] = revision
        manifest["built_at"] = datetime.now(timezone.utc).isoformat()
        (stage / "build-identity.json").write_text(json.dumps(manifest), encoding="utf-8")
        env = os.environ.copy()
        env.update({"LENS_BUILD_STAGE": str(stage), "LENS_BUILD_MODE": "onedir" if args.onedir else "onefile"})
        # PyInstaller COLLECT replaces its output directory. Build into a fresh
        # temporary directory, then copy application files to preserve data/.
        temporary_output = Path(temporary) / "dist"
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(temporary_output), "--workpath", str(Path(temporary) / "pyinstaller"), str(BACKEND_DIR / "packaging" / "LensInspection.spec")],
            cwd=BACKEND_DIR, env=env, check=True,
        )
        built_root = temporary_output / APP_NAME if args.onedir else temporary_output
        if not (built_root / executable_name).is_file():
            raise FileNotFoundError(f"PyInstaller did not produce the expected executable: {built_root / executable_name}")
        shutil.copytree(built_root, package_root, dirs_exist_ok=True)
        # A native child must not unpack/re-enter the full service archive.
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", str(Path(temporary) / "worker-dist"), "--workpath", str(Path(temporary) / "worker-build"), str(BACKEND_DIR / "packaging" / "HalconWorker.spec")],
            cwd=BACKEND_DIR, env=env, check=True,
        )
        copy_application_tree(Path(temporary) / "worker-dist" / "halcon-worker", package_root / "halcon-worker")
    executable = package_root / executable_name
    if not executable.is_file():
        raise FileNotFoundError(f"PyInstaller did not produce the expected executable: {executable}")
    seed_data(package_root, frontend, args.algorithm_dir)
    (package_root / "build-manifest.json").write_text(json.dumps({"application": APP_NAME, "platform": target, "arch": node_details["arch"], "node_version": node_details["version"], "python_version": platform.python_version(), "mode": "onedir" if args.onedir else "onefile", "built_at": datetime.now(timezone.utc).isoformat()}, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(BACKEND_DIR / "PORTABLE_DEPLOYMENT.md", package_root / "PORTABLE_DEPLOYMENT.md")
    return executable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend", type=Path, default=DEFAULT_FRONTEND_DIR, help="Next project directory (default: ../FRONTEND/NEW)")
    parser.add_argument("--node", type=Path, help="Native Node executable to bundle; defaults to the installed node")
    parser.add_argument("--output", type=Path, help="Output directory (default: dist/portable-<platform>-<architecture>)")
    parser.add_argument("--target", choices=("windows", "linux"), help="Optional platform assertion; cross-compiling is unsupported")
    parser.add_argument("--onedir", action="store_true", help="Keep resources alongside the launcher for faster startup; copy the whole output folder")
    parser.add_argument("--skip-frontend", action="store_true", help="Reuse a frontend built by this script on the same platform and architecture")
    parser.add_argument("--algorithm-dir", type=Path, help="Optionally seed external data/halcon/algorithms with .hdev/.hdvp/.hdpl files only")
    args = parser.parse_args()
    try:
        executable = build(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Portable build failed: {error}", file=sys.stderr)
        return 1
    print(f"Built: {executable}\nConfigure {executable.parent / 'data' / 'config.json'} and supply the matching HALCON bridge, runtime and license before inspection.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
