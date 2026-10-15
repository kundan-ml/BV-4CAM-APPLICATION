"""Create a clean, transferable Windows source folder and ZIP.

No Windows executable is cross-compiled here. Run the included build script on
Windows with licensed HALCON development files to build the DLL and launcher.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import zipfile


BACKEND_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_ROOT.parent
ROOT_TREES = {
    "BACKEND": frozenset({"app", "config", "tests", "packaging"}),
    "FRONTEND/NEW": frozenset({"src", "public", "config", "scripts", "docs"}),
    "HALCON-EXPORT": frozenset({"src", "include", "DSM BV 4Cam"}),
}
IGNORED_DIRS = frozenset({".git", "node_modules", "__pycache__", ".cache", ".turbo", ".vercel", ".idea", ".vscode", "__MACOSX"})
PRIVATE_SUFFIXES = frozenset({".dat", ".lic", ".pem", ".key", ".pfx", ".p12", ".sqlite3", ".sqlite", ".db", ".jsonl"})
BINARY_SUFFIXES = frozenset({".exe", ".dll", ".so", ".dylib", ".pyd", ".pyc", ".pyo", ".o", ".obj", ".a", ".lib", ".pdb", ".exp", ".zip", ".7z", ".gz", ".tgz", ".tar"})
SOURCE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx", ".cjs", ".mjs", ".json", ".md", ".txt", ".css", ".yml", ".yaml", ".ps1", ".cmd", ".bat"})
HALCON_SUFFIXES = frozenset({".cpp", ".c", ".h", ".hpp", ".hdev", ".hdpl", ".hdvp", ".cmake", ".md", ".txt"})
WINDOWS_HELPERS = ("Build-Windows.ps1", "Build-Windows.cmd", "README_WINDOWS.md")
REQUIRED_FILES = (
    "BACKEND/app/main.py", "BACKEND/portable.py", "BACKEND/launcher.py",
    "BACKEND/build_portable.py", "BACKEND/requirements-build.txt", "BACKEND/requirements.txt",
    "BACKEND/packaging/LensInspection.spec", "BACKEND/packaging/config.example.json",
    "BACKEND/config/tray-layout.json", "BACKEND/config/status-symbol-legend.json",
    "FRONTEND/NEW/package.json", "FRONTEND/NEW/package-lock.json", "FRONTEND/NEW/next.config.ts",
    "FRONTEND/NEW/src/app/layout.tsx", "FRONTEND/NEW/config/ui-preferences.json",
    "HALCON-EXPORT/CMakeLists.txt", "HALCON-EXPORT/include/lens_halcon_bridge.h",
    "HALCON-EXPORT/src/dsm_halcon_bridge.cpp", "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdev",
    "HALCON-EXPORT/DSM BV 4Cam/DSM_BV.hdpl", *WINDOWS_HELPERS,
)


def excluded_file(path: Path) -> bool:
    name = path.name.lower()
    return (
        name.startswith((".env", "._")) or name in {"env", "config.env", ".ds_store", "thumbs.db"}
        or path.suffix.lower() in PRIVATE_SUFFIXES | BINARY_SUFFIXES
        or ".so." in name or name.endswith((".tsbuildinfo", ".backup", ".bak", ".log"))
        or name.startswith("status-symbol-legend__")
    )


def allowed_file(component: str, relative: Path) -> bool:
    if excluded_file(relative):
        return False
    if component == "HALCON-EXPORT":
        return relative.suffix.lower() in HALCON_SUFFIXES
    if component == "FRONTEND/NEW" and relative.parts[0] == "public":
        return True  # Preserve real UI assets, not screenshots at the source root.
    if component == "BACKEND" and relative.as_posix() == "Oklin3-Handbuch_V8.0_en.pdf":
        return True
    if component == "BACKEND" and relative.as_posix() == "packaging/config.example.env":
        return True  # Sanitized template only; never copy a machine's real env.
    return relative.suffix.lower() in SOURCE_SUFFIXES or relative.name in {".gitignore", "Dockerfile", "LensInspection.spec"}


def copy_component(source: Path, destination: Path, component: str) -> None:
    if not source.is_dir():
        raise FileNotFoundError(f"Source component not found: {source}")
    source = source.resolve()
    for current, directories, filenames in os.walk(source):
        relative_directory = Path(current).relative_to(source)
        retained = []
        for name in sorted(directories):
            relative = relative_directory / name
            if name in IGNORED_DIRS or name.startswith((".next", ".build", ".venv")):
                continue
            if len(relative.parts) == 1 and name not in ROOT_TREES[component]:
                continue
            if component == "HALCON-EXPORT" and name.lower() in {"storage", "data", "logs", "license", "licenses"}:
                continue
            candidate = source / relative
            if candidate.is_symlink():
                raise ValueError(f"Source directory symlink cannot be exported safely: {candidate}")
            retained.append(name)
        directories[:] = retained
        for name in sorted(filenames):
            relative = relative_directory / name
            if not allowed_file(component, relative):
                continue
            candidate = source / relative
            if candidate.is_symlink() and not candidate.resolve().is_relative_to(source):
                raise ValueError(f"Refusing source symlink outside {component}: {candidate}")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, target)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_export(destination: Path) -> None:
    missing = [name for name in REQUIRED_FILES if not (destination / name).is_file()]
    if missing:
        raise ValueError("Export is incomplete: " + ", ".join(missing))
    for file in destination.rglob("*"):
        if file.is_file() and excluded_file(file):
            raise ValueError(f"Private/generated artifact unexpectedly exported: {file}")
    for name in (
        "FRONTEND/NEW/package.json", "FRONTEND/NEW/package-lock.json",
        "FRONTEND/NEW/config/ui-preferences.json", "BACKEND/config/tray-layout.json",
        "BACKEND/config/status-symbol-legend.json", "BACKEND/packaging/config.example.json",
    ):
        json.loads((destination / name).read_text(encoding="utf-8-sig"))


def create_export(backend: Path, frontend: Path, halcon: Path, destination: Path) -> tuple[Path, Path]:
    destination = destination.expanduser().resolve()
    archive = destination.with_name(destination.name + ".zip")
    checksum = archive.with_name(archive.name + ".sha256")
    if destination.exists() or archive.exists() or checksum.exists():
        raise FileExistsError(f"Choose a new output path; export artifacts already exist: {destination}")
    for source in (backend, frontend, halcon):
        if destination.is_relative_to(source.resolve()):
            raise ValueError("Export output must be outside the source component directories")
    destination.mkdir(parents=True)
    for component, source in (("BACKEND", backend), ("FRONTEND/NEW", frontend), ("HALCON-EXPORT", halcon)):
        copy_component(source, destination / component, component)
    for name in WINDOWS_HELPERS:
        source = backend / "packaging" / "windows" / name
        if not source.is_file():
            raise FileNotFoundError(f"Windows build helper missing: {source}")
        shutil.copy2(source, destination / name)
    # Batch launchers use native Windows line endings; source code is untouched.
    command = destination / "Build-Windows.cmd"
    command.write_bytes(command.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    validate_export(destination)
    files = [
        {"path": file.relative_to(destination).as_posix(), "bytes": file.stat().st_size, "sha256": sha256_file(file)}
        for file in sorted(destination.rglob("*")) if file.is_file()
    ]
    manifest = {
        "application": "Emage Group Lens Inspection", "kind": "windows-x64-source-export",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "contains_built_windows_executable": False,
        "components": list(ROOT_TREES), "file_count": len(files),
        "total_source_bytes": sum(int(file["bytes"]) for file in files),
        "excluded": ["private env/license files", "vendor HALCON runtime", "Linux/Windows binaries", "installed dependencies", "build caches", "inspection datasets/history", "Git metadata"],
        "files": files,
    }
    (destination / "EXPORT_MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zipped:
        for file in sorted(destination.rglob("*")):
            if file.is_file():
                zipped.write(file, arcname=f"{destination.name}/{file.relative_to(destination).as_posix()}")
    with zipfile.ZipFile(archive) as zipped:
        invalid = zipped.testzip()
        if invalid:
            raise ValueError(f"ZIP integrity check failed: {invalid}")
    checksum.write_text(f"{sha256_file(archive)}  {archive.name}\n", encoding="ascii")
    return destination, archive


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=BACKEND_ROOT)
    parser.add_argument("--frontend", type=Path, default=PROJECT_ROOT / "FRONTEND" / "NEW")
    parser.add_argument("--halcon", type=Path, default=PROJECT_ROOT / "HALCON-EXPORT")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "EXPORT" / f"Emage-LensInspection-Windows-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}")
    args = parser.parse_args()
    try:
        folder, archive = create_export(args.backend.resolve(), args.frontend.resolve(), args.halcon.resolve(), args.output)
    except (OSError, ValueError) as error:
        print(f"Windows source export failed: {error}", file=sys.stderr)
        return 1
    print(f"Export folder: {folder}\nTransfer ZIP: {archive}\nRead README_WINDOWS.md and build on Windows; this ZIP does not contain a Windows EXE yet.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
