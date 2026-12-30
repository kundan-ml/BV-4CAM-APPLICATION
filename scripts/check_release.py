#!/usr/bin/env python3
"""Read-only release inventory checks; never load HALCON or inspect licence keys."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import struct
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {
    "windows": ("windows-x64", "lens_halcon_dsm_bridge.dll", "x86_64-pc-windows-msvc", ".exe"),
    "linux": ("linux-x64", "liblens_halcon_dsm_bridge.so", "x86_64-unknown-linux-gnu", ""),
}
DEFAULTS = {
    "config.json", "ui-preferences.json", "config/tray-layout.json",
    "config/status-symbol-legend.json", "config/ml-inspection.json",
    "config/classification-inspection.json", "config/ml-inspection-tiled.ini", "halcon/algorithms/DSM_BV.hdev",
    "halcon/algorithms/DSM_BV.hdpl",
}
PRIVATE_PARTS = {"licenses", "licences", "evaluation", "uploads", "previews", "catalogs", "results"}
PRIVATE_SUFFIXES = {".dat", ".lic", ".sqlite", ".sqlite3", ".db", ".jsonl", ".db-wal", ".db-shm", ".sqlite-wal", ".sqlite-shm", ".sqlite3-wal", ".sqlite3-shm"}
PRIVATE_NAMES = {".env", "config.env", "storage_runtime.json", "statistics_runtime.json", "auth.json"}


def digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def require_file(path: Path) -> None:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Missing regular release input, or unsafe symlink: {path.relative_to(ROOT)}")


def private_name(name: str) -> bool:
    normalized = PurePosixPath(name.replace("\\", "/"))
    if normalized.is_absolute() or ".." in normalized.parts or (normalized.parts and ":" in normalized.parts[0]):
        return True
    parts = {part.lower() for part in normalized.parts}
    basename = normalized.name.lower()
    return bool(parts & PRIVATE_PARTS or normalized.suffix.lower() in PRIVATE_SUFFIXES
                or basename in PRIVATE_NAMES or basename.startswith(".env"))


def regular_files(directory: Path) -> dict[str, Path]:
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError(f"Missing prepared resource directory: {directory}")
    files = {}
    for path in directory.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Resource symlinks are not permitted: {path}")
        if path.is_file():
            files[path.relative_to(directory).as_posix()] = path
    return files


def check_binary(path: Path, operating_system: str) -> None:
    with path.open("rb") as stream:
        header = stream.read(64)
        if operating_system == "linux":
            if len(header) < 64 or header[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", header, 18)[0] != 62:
                raise ValueError(f"Expected an x86-64 Linux ELF: {path.name}")
        else:
            if header[:2] != b"MZ" or len(header) < 64:
                raise ValueError(f"Expected a Windows PE binary: {path.name}")
            stream.seek(struct.unpack_from("<I", header, 60)[0])
            pe = stream.read(26)
            if pe[:4] != b"PE\0\0" or struct.unpack_from("<H", pe, 4)[0] != 0x8664:
                raise ValueError(f"Expected an x86-64 Windows PE binary: {path.name}")


def check_inventory() -> dict:
    required = (
        "FRONTEND/NEW/package.json", "FRONTEND/NEW/package-lock.json",
        "FRONTEND/NEW/config/ui-preferences.json", "BACKEND/build_portable.py",
        "BACKEND/portable.py", "BACKEND/launcher.py", "BACKEND/requirements-build.txt",
        "BACKEND/native_worker.py", "BACKEND/packaging/HalconWorker.spec",
        "BACKEND/packaging/config.example.json", "BACKEND/config/tray-layout.json",
        "BACKEND/config/status-symbol-legend.json", "BACKEND/config/ml-inspection.json",
        "BACKEND/config/classification-inspection.json", "BACKEND/config/ml-inspection-tiled.ini", "DESKTOP/package.json",
        "DESKTOP/src-tauri/tauri.conf.json", "DESKTOP/src-tauri/Cargo.toml",
        "NATIVE_MANIFEST.json",
    )

    
    for filename in required:
        require_file(ROOT / filename)
    manifest = json.loads((ROOT / "NATIVE_MANIFEST.json").read_text(encoding="utf-8"))
    for item in manifest["binaries"] + manifest["algorithms"]:
        key = "source_path" if item in manifest["algorithms"] else "path"
        path = ROOT / item[key]
        require_file(path)
        if digest(path) != item["sha256"]:
            raise ValueError(f"Native/algorithm hash mismatch: {item[key]}")
        if "size_bytes" in item and path.stat().st_size != item["size_bytes"]:
            raise ValueError(f"Native binary size mismatch: {item[key]}")
        if item in manifest["binaries"]:
            check_binary(path, item["platform"].split("-")[0])
    source = manifest["source"]
    if digest(ROOT / source["bridge_source_path"]) != source["bridge_source_sha256"]:
        raise ValueError("Bridge source no longer matches the inspected native manifest")
    for path in (ROOT / "NATIVE").rglob("*"):
        if path.is_file() and private_name(path.relative_to(ROOT / "NATIVE").as_posix()):
            raise ValueError("Private runtime material must not be stored under NATIVE")
    licence = manifest["licence"]
    evaluation = licence["provided_private_file"]
    if evaluation["classification"] != "evaluation_not_production_runtime":
        raise ValueError("Supplied evaluation licence must not be described as production runtime")
    if evaluation["include_in_ci_artifacts"] or evaluation["automatically_selected_for_production"]:
        raise ValueError("Evaluation licence must remain outside packaged defaults/CI artifacts")
    private_file = ROOT / evaluation["path"]
    if private_file.exists() and digest(private_file) != evaluation["sha256"]:
        raise ValueError("Private evaluation file changed; re-audit classification without printing its contents")
    if (ROOT / ".git").exists():
        tracked = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
        for encoded in tracked.split(b"\0"):
            name = encoded.decode("utf-8", errors="replace")
            if not name:
                continue
            # Examples are intentionally public source; deployment data is not.
            allowed_example = name == "data/config.example.json" or PurePosixPath(name).name in {".env.example", ".env.sample"}
            if (name.startswith("data/") or private_name(name)) and not allowed_example:
                raise ValueError(f"Private runtime material is tracked by Git: {name}")
    print("PASS: source inventory, real Windows/Linux binaries, hashes and licence classification")
    print("NOTICE: production runtime licence is not supplied; target HALCON execution is not certified")
    return manifest


def check_prepared(operating_system: str, manifest: dict) -> None:
    platform_name, bridge_name, triple, extension = PLATFORMS[operating_system]
    resources = ROOT / "DESKTOP" / "src-tauri" / "resources"
    defaults = regular_files(resources / "defaults")
    if set(defaults) != DEFAULTS:
        missing = sorted(DEFAULTS - set(defaults))
        unexpected = sorted(set(defaults) - DEFAULTS)
        raise ValueError(
            "Prepared defaults must use the exact public allowlist; "
            f"missing {missing}; unexpected {unexpected}"
        )
    native = regular_files(resources / "native")
    if set(native) != {bridge_name}:
        raise ValueError(f"Only the current platform bridge may be packaged: {sorted(native)}")
    expected = next(item for item in manifest["binaries"] if item["platform"] == platform_name)
    if digest(native[bridge_name]) != expected["sha256"]:
        raise ValueError("Prepared HALCON bridge does not match the inspected manifest")
    for item in manifest["algorithms"]:
        path = resources / "defaults" / "halcon" / "algorithms" / Path(item["path"]).name
        if digest(path) != item["sha256"]:
            raise ValueError("Prepared algorithm does not match the inspected source")
    for filename, path in {**defaults, **native}.items():
        if private_name(filename):
            raise ValueError(f"Private runtime material in packaged resources: {filename}")
    config = json.loads(defaults["config.json"].read_text(encoding="utf-8"))
    if (config.get("app_host") != "127.0.0.1" or config.get("frontend_host") != "127.0.0.1"
            or config.get("frontend_open_browser") is not False or config.get("auto_create_demo") is not False):
        raise ValueError("Desktop defaults must bind loopback, avoid an extra browser and disable demo creation")
    if config.get("halcon_license_file") != "halcon/licenses/license.dat":
        raise ValueError("Desktop defaults must require the separately supplied production licence")
    if config.get("halcon_root"):
        raise ValueError("A build-machine HALCON installation path must not be embedded in public defaults")
    sidecar = ROOT / "DESKTOP" / "src-tauri" / "binaries" / f"lens-service-{triple}{extension}"
    require_file(sidecar)
    check_binary(sidecar, operating_system)
    preparation = json.loads((ROOT / "DESKTOP" / "src-tauri" / "prepare-manifest.json").read_text())
    if digest(sidecar) != preparation["sidecar"]["sha256"]:
        raise ValueError("Prepared application sidecar hash mismatch")
    worker = regular_files(resources / "halcon-worker")
    worker_name = "halcon-worker" + extension
    if worker_name not in worker or not any(name.startswith("_internal/") for name in worker):
        raise ValueError("Prepared dedicated HALCON worker or its Python runtime is missing")
    check_binary(worker[worker_name], operating_system)
    if {name: digest(path) for name, path in worker.items()} != preparation.get("native_worker"):
        raise ValueError("Prepared dedicated HALCON worker hash inventory mismatch")
    for name in worker:
        if private_name(name):
            raise ValueError(f"Private runtime material in packaged worker: {name}")
    print(f"PASS: exact public resource allowlist, native {platform_name} sidecar and separate licence path")


def check_external_halcon_runtime(directory: Path) -> None:
    """AppImage may contain our bridge, never a build PC's HALCON installation."""
    for appdir in directory.glob("appimage/*.AppDir"):
        for path in appdir.rglob("*"):
            name = path.name.lower()
            if (name.startswith(("libhalcon", "libhdevengine")) and ".so" in name
                    and (path.is_file() or path.is_symlink())):
                raise ValueError(f"HALCON runtime must remain separately installed, not bundled: {path.relative_to(directory)}")


def check_artifacts(directory: Path, *, bundles_only: bool = False, operating_system: str | None = None) -> None:
    if not directory.is_dir():
        raise ValueError(f"Artifact directory does not exist: {directory}")
    check_external_halcon_runtime(directory)
    found = 0
    # Tauri keeps AppDir/NSIS build intermediates beside its finished packages.
    # Validate exactly the same installer paths CI uploads, not those generated
    # runtime trees (which legitimately contain symlinks and data/cache files).
    patterns = {"windows": ("nsis/*-setup.exe",), "linux": ("deb/*.deb", "appimage/*.AppImage")}
    if bundles_only and operating_system:
        for pattern in patterns[operating_system]:
            if not any(directory.glob(pattern)):
                raise ValueError(f"Required {operating_system} installer is missing: {pattern}")
    paths = (path for pattern in ("nsis/*-setup.exe", "deb/*.deb", "appimage/*.AppImage")
             for path in directory.glob(pattern)) if bundles_only else directory.rglob("*")
    for path in paths:
        if path.is_symlink():
            raise ValueError(f"Artifact symlinks are not permitted: {path.name}")
        if not path.is_file():
            continue
        name = path.relative_to(directory).as_posix()
        if private_name(name):
            raise ValueError(f"Private file must not be included in an artifact: {name}")
        found += 1
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                if any(private_name(member.filename) for member in archive.infolist()):
                    raise ValueError(f"Archive contains a private or unsafe entry: {name}")
        elif path.name.endswith((".tar", ".tar.gz", ".tgz", ".tar.xz")):
            with tarfile.open(path, "r:*") as archive:
                if any(private_name(member.name) or member.issym() or member.islnk() for member in archive):
                    raise ValueError(f"Archive contains a private or unsafe entry: {name}")
    if not found:
        raise ValueError("No build artifacts were found")
    print(f"PASS: {found} artifact files; no exposed private paths or unsafe ZIP/TAR entries")
    print("NOTICE: opaque installers are protected by the checked pre-bundle resource allowlist, not decrypted here")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", action="store_true", help="Also verify the target-specific staged Tauri resources")
    parser.add_argument("--platform", choices=tuple(PLATFORMS), default=platform.system().lower())
    parser.add_argument("--artifact-dir", type=Path, help="Read-only output path/archive checks; never upload files")
    parser.add_argument("--bundles-only", action="store_true", help="Check only finished Tauri NSIS/DEB/AppImage paths, matching the CI upload allowlist")
    args = parser.parse_args()
    try:
        manifest = check_inventory()
        if args.prepared:
            if args.platform not in PLATFORMS:
                raise ValueError("Prepared builds support only Windows x64 and Linux x64")
            check_prepared(args.platform, manifest)
        if args.artifact_dir:
            check_artifacts(args.artifact_dir.resolve(), bundles_only=args.bundles_only, operating_system=args.platform)
    except (OSError, ValueError, KeyError, StopIteration, struct.error, subprocess.CalledProcessError, zipfile.BadZipFile, tarfile.TarError) as error:
        print(f"RELEASE CHECK FAILED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
