"""Export a built Windows application, clean sources and optional real test sample."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import zipfile

import export_windows

ROOT = Path(__file__).resolve().parent.parent


def move_directory_entry(source: Path, target: Path) -> None:
    # Same-volume rename preserves nested exports without Windows MAX_PATH copies.
    def native(path: Path) -> str:
        value = str(path.resolve())
        return "\\\\?\\" + value if os.name == "nt" else value
    try:
        os.replace(native(source), native(target))
    except PermissionError:
        # Explorer can hold an ancestor open while allowing its files to move.
        # Keep a full backup before attempting the requested export cleanup.
        if not source.resolve().is_relative_to((ROOT / "EXPORT").resolve()):
            raise
        if source.is_dir():
            shutil.copytree(native(source), native(target))
            shutil.rmtree(native(source))
        else:
            shutil.copy2(native(source), native(target))
            source.unlink()


def export(output: Path, sample_dir: Path | None = None, latest_only: bool = False) -> Path:
    output = output.resolve()
    release = ROOT / "RELEASE"
    if any(output.is_relative_to(ROOT / component) for component in ("RELEASE", "BACKEND", "FRONTEND", "HALCON-EXPORT")):
        raise ValueError("Export must be outside application/source directories to preserve existing files.")
    destination = output
    if latest_only:
        if output != (ROOT / "EXPORT").resolve():
            raise ValueError("--latest-only cleanup is limited to this project's EXPORT folder.")
        output = ROOT / ".build-cache/export-staging" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    bundle = output / "LensInspection-Windows-x64"
    if bundle.exists() or bundle.with_suffix(".zip").exists():
        bundle = output / (bundle.name + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    if not (release / "LensInspection.exe").is_file():
        raise FileNotFoundError("Build RELEASE/LensInspection.exe first.")
    bundle.mkdir(parents=True)
    app = bundle / "Application"
    app.mkdir()
    shutil.copy2(release / "LensInspection.exe", app / "LensInspection.exe")
    for name in ("build-manifest.json",):
        if (release / name).is_file():
            shutil.copy2(release / name, app / name)
    # Carry appearance and algorithm assets; leave this PC's accounts/history/data intact.
    selected = ["ui-preferences.json", "config/tray-layout.json", "config/status-symbol-legend.json",
                "halcon/lens_halcon_dsm_bridge.dll", "halcon/algorithms/DSM_BV.hdev", "halcon/algorithms/DSM_BV.hdpl"]
    for name in selected:
        source = release / "data" / name
        if not source.is_file():
            raise FileNotFoundError(f"Required release file missing: {source}")
        target = app / "data" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    if latest_only:
        licenses = release / "data/halcon/licenses"
        if licenses.is_dir():
            for source in licenses.iterdir():
                if source.is_file() and source.suffix.lower() == ".dat":
                    target = app / "data/halcon/licenses" / source.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
    config = json.loads((release / "data/config.json").read_text(encoding="utf-8-sig"))
    relative = {"halcon_root": "", "halcon_license_file": "", "halcon_arch": "x64-win64",
                "halcon_bridge_lib": "halcon/lens_halcon_dsm_bridge.dll", "dsm_algo_dir": "halcon/algorithms",
                "storage_root": "storage", "frontend_node_path": "", "frontend_server_dir": "",
                "frontend_ui_config": "ui-preferences.json", "manual_file": "",
                "frontend_enabled": True, "frontend_open_browser": True}
    for key, value in relative.items():
        for alias in list(config):
            if alias.lower() == key:
                del config[alias]
        config[key] = value
    (app / "data/config.json").write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    manual = ROOT / "BACKEND/Oklin3-Handbuch_V8.0_en.pdf"
    if manual.is_file():
        shutil.copy2(manual, app / "data" / manual.name)
    (app / "Start.cmd").write_bytes(b'@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nLensInspection.exe\r\n')
    (app / "Check-Config.cmd").write_bytes(b'@echo off\r\nsetlocal\r\ncd /d "%~dp0"\r\nLensInspection.exe --check-config\r\npause\r\n')
    sample_files = []
    if sample_dir:
        groups: dict[tuple[str, str], dict[str, Path]] = {}
        for image in sorted(sample_dir.resolve().rglob("*")):
            match = re.match(r"^(.*)#([1-4])\.(tif|tiff)$", image.name, re.IGNORECASE)
            if image.is_file() and match:
                groups.setdefault((str(image.parent), match[1]), {})[match[2]] = image
        group = next((files for files in groups.values() if len(files) == 4), None)
        if group is None:
            raise ValueError("Sample folder must contain one matching #1/#2/#3/#4 TIFF image set.")
        (bundle / "TestImages").mkdir()
        for camera in "1234":
            source = group[camera]
            shutil.copy2(source, bundle / "TestImages" / source.name)
            sample_files.append("TestImages/" + source.name)
    templates = ROOT / "BACKEND/packaging/windows"
    shutil.copy2(templates / "TRANSFER_README.md", bundle / "README.md")
    shutil.copy2(templates / "Test-Inspection.ps1", bundle / "Test-Inspection.ps1")
    if latest_only:
        (bundle / "README.md").write_text(
            "# Latest Windows x64 build\n\n"
            "Copy this entire Latest folder to a writable location. Run Application/Check-Config.cmd, "
            "then Application/Start.cmd. Python and Node are bundled. Frontend: http://127.0.0.1:3000 "
            "unless changed in Application/data/config.json.\n\n"
            "Install matching HALCON 26.05 Progress x64 on the receiving PC. Its installation path "
            "comes from HALCONROOT or HALCON_ROOT. Vendor runtime files are not included.\n\n"
            "Local .dat licenses from RELEASE/data/halcon/licenses are included when present. "
            "A single .dat file in Application/data/halcon/licenses is discovered automatically, "
            "including lisance.dat; license.dat takes precedence among local files. HALCON_LICENSE_FILE "
            "overrides local discovery. Each receiving PC needs a license valid for that PC.\n\n"
            "The application starts in Automatic mode. Use its operation button to switch modes. "
            "A missing/incomplete HALCON installation or unavailable license shows a Windows error "
            "dialog and prevents frontend startup. --check-config is a noninteractive path check.\n\n"
            "A failed image set is saved and shown as Inspection error, and the batch continues to "
            "the next lens. Such results use WARN in the API and count as non-OK. The workstation "
            "layout supports 1080p displays at 125% scaling with larger readable text.\n\n"
            "Zoom and pan are shared across all four illuminations for the selected lens. "
            "Each dataset/lens keeps its own view when switching to other lenses.\n\n"
            "Starting again stops the previous managed LensInspection instance on those ports. "
            "Unrelated listeners are preserved. Closing the last frontend tab stops both servers "
            "after 10 seconds; refreshes and other open tabs keep them running.\n\n"
            "Run powershell -NoProfile -ExecutionPolicy Bypass -File .\\Test-Inspection.ps1 "
            "to test the included four images against licensed inference without changing history.\n\n"
            "TRANSFER_MANIFEST.json contains file hashes. Source and build caches are omitted. "
            "Rebuild from the original project using Build-Windows.ps1 -LatestExport; see "
            "BUILD_COMMANDS.md there. Previous exports are archived under .build-cache/export-archive "
            "outside EXPORT. Existing users/history are not included or deleted.\n", encoding="utf-8")
        manifest_files = [{"path": p.relative_to(bundle).as_posix(), "bytes": p.stat().st_size,
                           "sha256": export_windows.sha256_file(p)} for p in sorted(bundle.rglob("*")) if p.is_file()]
        (bundle / "TRANSFER_MANIFEST.json").write_text(json.dumps({"kind": "windows-x64-latest-build", "files": manifest_files}, indent=2) + "\n", encoding="utf-8")
        destination.mkdir(parents=True, exist_ok=True)
        old_items = list(destination.iterdir())
        # Check every resolved target before moving anything; never follow an external junction.
        if any(not item.resolve().is_relative_to(destination) for item in old_items):
            raise ValueError("EXPORT contains a link outside the export folder; cleanup refused.")
        if old_items:
            backup = ROOT / ".build-cache/export-archive" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup.mkdir(parents=True)
            for item in old_items:
                move_directory_entry(item, backup / item.name)
            print(f"Previous exports preserved outside EXPORT: {backup}")
        latest = destination / "Latest"
        move_directory_entry(bundle, latest)
        print(f"Latest runnable build: {latest}")
        return latest
    export_windows.create_export(ROOT / "BACKEND", ROOT / "FRONTEND/NEW", ROOT / "HALCON-EXPORT", bundle / "Source")
    # The outer transfer ZIP includes Source; keep its separate checksum/ZIP outside it.
    for suffix in (".zip", ".zip.sha256"):
        generated = bundle / ("Source" + suffix)
        target = output / (bundle.name + "-Source" + suffix)
        generated.rename(target)
        if suffix == ".zip.sha256":
            source_archive = target.with_name(target.name.removesuffix(".sha256"))
            target.write_text(export_windows.sha256_file(source_archive) + "  " + source_archive.name + "\n", encoding="utf-8")
    files = [{"path": p.relative_to(bundle).as_posix(), "bytes": p.stat().st_size,
              "sha256": export_windows.sha256_file(p)} for p in sorted(bundle.rglob("*")) if p.is_file()]
    manifest = {"kind": "windows-x64-transfer", "halcon_version_required": "26.05 x64",
                "vendor_environment": ["HALCONROOT or HALCON_ROOT", "HALCON_LICENSE_FILE (optional with native licensing)"],
                "bundled_python_and_node": True, "license_or_vendor_runtime_bundled": False,
                "existing_users_or_history_bundled": False, "test_images": sample_files, "files": files}
    (bundle / "TRANSFER_MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    archive = bundle.with_suffix(".zip")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                zipped.write(file, bundle.name + "/" + file.relative_to(bundle).as_posix())
    checksum = export_windows.sha256_file(archive)
    archive.with_name(archive.name + ".sha256").write_text(checksum + "  " + archive.name + "\n", encoding="utf-8")
    print(f"Transfer folder: {bundle}\nTransfer ZIP: {archive}")
    return bundle


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "EXPORT")
    parser.add_argument("--sample-dir", type=Path)
    parser.add_argument("--latest-only", action="store_true", help="Keep only EXPORT/Latest; archive previous exports outside EXPORT")
    args = parser.parse_args()
    export(args.output, args.sample_dir, args.latest_only)
