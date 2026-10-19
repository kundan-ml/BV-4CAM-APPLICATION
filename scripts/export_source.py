#!/usr/bin/env python3
"""Export tracked public release sources, never local data or build caches."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_release import check_inventory, private_name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    destination = parser.parse_args().destination.resolve()
    if destination.exists():
        raise ValueError("Choose a new destination; existing exports are never overwritten")
    check_inventory()
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    files = []
    for name in filter(None, names):
        source = ROOT / name
        if private_name(name) or source.is_symlink() or not source.is_file():
            raise ValueError(f"Unsafe export input: {name}")
        files.append((name, source))
    destination.mkdir(parents=True)
    for name, source in files:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    print(f"Exported {len(files)} public source files to {destination}")


if __name__ == "__main__":
    main()
