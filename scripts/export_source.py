#!/usr/bin/env python3
"""Export release sources and an optional, explicit Windows model payload."""
import argparse
from configparser import ConfigParser
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_release import check_inventory, digest, private_name


def windows_model_payload(destination: Path) -> list[str]:
    assets = destination / "ML-ASSETS"
    config = assets / "config"
    config.mkdir(parents=True)
    models = {
        "models/ml/epoch54.pt": ROOT / "MODELS/epoch54.pt",
        "models/ml-tiled/last.pt": ROOT / "MODELS/detection_tilling/last.pt",
        "models/classification/Checkpoint-0148.hdf5": ROOT / "MODELS/new_classification/Checkpoint-0148.hdf5",
    }
    for filename, source in models.items():
        target = assets / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    detection = ConfigParser(interpolation=None, delimiters=("=",))
    detection.optionxform = str
    with (ROOT / "data/config/ml-inspection.ini").open(encoding="utf-8-sig") as source:
        detection.read_file(source)
    detection["model"].update(model_path="models/ml/epoch54.pt", python_executable="", device="auto")
    with (config / "ml-inspection.ini").open("w", encoding="utf-8") as target:
        detection.write(target)

    tiled = ConfigParser(interpolation=None, delimiters=("=",))
    tiled.optionxform = str
    tiled.read(ROOT / "data/config/ml-inspection-tiled.ini", encoding="utf-8-sig")
    tiled["model"].update(model_path="models/ml-tiled/last.pt", python_executable="", device="auto")
    with (config / "ml-inspection-tiled.ini").open("w", encoding="utf-8") as target:
        tiled.write(target)

    classification = json.loads((ROOT / "data/config/classification-inspection.json").read_text(encoding="utf-8-sig"))
    classification.update(
        model_path="models/classification/Checkpoint-0148.hdf5",
        python_executable="",
        device="cpu",
    )
    (config / "classification-inspection.json").write_text(
        json.dumps(classification, indent=2) + "\n", encoding="utf-8"
    )
    return [path.relative_to(destination).as_posix() for path in sorted(assets.rglob("*")) if path.is_file()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--windows-handoff", action="store_true", help="Include working sources, trusted model files and portable model settings for a local Windows transfer")
    args = parser.parse_args()
    destination = args.destination.resolve()
    if destination.exists():
        raise ValueError("Choose a new destination; existing exports are never overwritten")
    if destination.is_relative_to(ROOT):
        raise ValueError("Export to a folder outside the source tree")
    check_inventory()
    git_args = ["git", "ls-files", "-z"]
    if args.windows_handoff:
        git_args += ["--cached", "--others", "--exclude-standard"]
    names = dict.fromkeys(subprocess.check_output(git_args, cwd=ROOT).decode().split("\0"))
    files = []
    excluded_logs = []
    excluded_outputs = []
    for name in filter(None, names):
        source = ROOT / name
        if args.windows_handoff and name.startswith("output/"):
            excluded_outputs.append(name)
            continue
        # Diagnostic logs can contain machine paths and dataset identifiers,
        # even when an older commit accidentally tracked them.
        if source.suffix.lower() == ".log":
            excluded_logs.append(name)
            continue
        if private_name(name) or source.is_symlink() or not source.is_file():
            raise ValueError(f"Unsafe export input: {name}")
        files.append((name, source))
    destination.mkdir(parents=True)
    for name, source in files:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    staged_names = [name for name, _ in files]
    if args.windows_handoff:
        staged_names += windows_model_payload(destination)
    manifest = {
        "schema_version": 1,
        "source_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "working_tree_changes": bool(subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT
        )),
        "excluded_logs": excluded_logs,
        "excluded_outputs": excluded_outputs,
        "files": {name: digest(destination / name) for name in staged_names},
    }
    (destination / "SOURCE-MANIFEST.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Exported {len(staged_names)} files to {destination}")


if __name__ == "__main__":
    main()
