#!/usr/bin/env python3
"""Rename numbered illumination images in place. Preview is the default."""

import argparse
import os
from pathlib import Path
import re
import sys


CHANNELS = {"1": "h", "2": "d", "3": "n", "4": "p"}
IMAGE_EXTENSIONS = {".bmp", ".tif", ".tiff", ".png", ".jpg", ".jpeg"}
CAMERA_SUFFIX = re.compile(r"#([1-4])$")


def raise_walk_error(error):
    raise error


def plan_renames(root):
    changes = []
    conflicts = []
    for folder, subfolders, names in os.walk(root, onerror=raise_walk_error):
        existing = {name.casefold() for name in names + subfolders}
        planned = set()
        for name in names:
            source = Path(folder) / name
            if source.suffix.lower() not in IMAGE_EXTENSIONS or source.is_symlink():
                continue

            match = CAMERA_SUFFIX.search(source.stem)
            if not match:
                continue

            base = source.stem[:match.start()]
            channel = CHANNELS[match.group(1)]
            stem = f"{base}.{channel}" if base else channel
            target = source.with_name(stem + source.suffix)
            key = target.name.casefold()
            if key in existing or key in planned:
                conflicts.append((source, target))
            else:
                planned.add(key)
                changes.append((source, target))

    return sorted(changes), sorted(conflicts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "folder", type=Path, nargs="?", default=Path.cwd(),
        help="Dataset folder to scan recursively (default: current folder)",
    )
    parser.add_argument("--apply", action="store_true", help="Apply the proposed renames")
    options = parser.parse_args()
    root = options.folder.expanduser().resolve()
    if not root.is_dir():
        parser.error(f"Dataset folder does not exist: {root}")

    completed = 0
    try:
        changes, conflicts = plan_renames(root)
        if conflicts:
            for source, target in conflicts:
                print(f"Conflict: {source.relative_to(root)} -> {target.relative_to(root)}", file=sys.stderr)
            print("Resolve the conflicting names first. No files were renamed.", file=sys.stderr)
            return 1

        for source, target in changes:
            if options.apply:
                if os.path.lexists(target):
                    raise FileExistsError(f"Destination already exists: {target}")
                source.rename(target)
                completed += 1
            print(f"{source.relative_to(root)} -> {target.relative_to(root)}")

        if options.apply:
            print(f"Renamed {completed} file(s) in place.")
        else:
            print(f"Preview: {len(changes)} file(s) would be renamed. Add --apply to rename them.")
    except OSError as error:
        print(f"Stopped after renaming {completed} file(s): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
