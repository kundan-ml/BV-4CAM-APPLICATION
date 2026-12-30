"""Publish inspected images by result class beneath a timestamped run folder."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.core.storage_budget import ensure_storage_space
from app.models.inspection import DefectPrediction

WINDOWS_DEVICE_NAME = re.compile(r"(?i:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])")


def inspection_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S_%f")


def _shorten(name: str, limit: int) -> str:
    if len(name) <= limit:
        return name
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    return f"{name[: limit - len(digest) - 1].rstrip(' ._')}_{digest}"


def is_failing_defect(defect: DefectPrediction) -> bool:
    if defect.class_outcome is not None:
        return defect.class_outcome == "NOK"
    return defect.tolerance == "AT"


def class_folders(status: str, defects: list[DefectPrediction]) -> tuple[str, ...]:
    names: dict[str, str] = {}
    for defect in sorted(defects, key=lambda item: (item.name.casefold(), item.name)):
        if not is_failing_defect(defect):
            continue
        label = defect.name.strip()
        if defect.source_engine == "ml" and label.startswith("ML:"):
            label = label.removeprefix("ML:").strip()
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", label)
        name = name.strip(" ._") or "defect"
        if name.casefold() in {
            "good",
            "warning",
            "nok",
        } or WINDOWS_DEVICE_NAME.fullmatch(name.split(".", 1)[0]):
            name = f"defect_{name}"
        name = _shorten(name, 60)
        names.setdefault(name.casefold(), name)
    if names:
        return tuple(names[key] for key in sorted(names))
    return ({"OK": "good", "WARN": "warning", "NOK": "nok"}[status],)


def image_basename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .") or "image"
    if WINDOWS_DEVICE_NAME.fullmatch(name.split(".", 1)[0]):
        name = f"image_{name}"
    return _shorten(name, 96)


def _shortcuts(links: list[tuple[Path, Path]]) -> None:
    if os.name != "nt":
        for shortcut, target in links:
            shortcut.unlink(missing_ok=True)
            shortcut.symlink_to(os.path.relpath(target, shortcut.parent))
        return

    script = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
foreach ($entry in (ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd()))) {
    $shortcut = $shell.CreateShortcut($entry.shortcut)
    $shortcut.TargetPath = $entry.target
    $shortcut.Save()
}
"""
    subprocess.run(
        [
            str(
                Path(os.environ["SystemRoot"])
                / "System32/WindowsPowerShell/v1.0/powershell.exe"
            ),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ],
        input=json.dumps(
            [{"shortcut": str(link), "target": str(target)} for link, target in links]
        ),
        encoding="ascii",
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=30,
    )


def _publish_copy(source: Path, destination: Path) -> None:
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=destination.parent) as temp:
        stage = Path(temp) / "image"
        try:
            stage.hardlink_to(source)
        except OSError:
            ensure_storage_space(destination.parent, source.stat().st_size)
            shutil.copy2(source, stage)
        stage.replace(destination)


def publish_class_images(
    root: Path, folders: tuple[str, ...], transfers: list[tuple[Path, Path]]
) -> None:
    """Publish staged files and index multiple classes without copying their pixels twice."""
    primary = root / folders[0]
    for staged, relative in transfers:
        target = primary / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(target)
        for other in folders[1:]:
            duplicate = root / other / relative
            duplicate.parent.mkdir(parents=True, exist_ok=True)
            _publish_copy(target, duplicate)

    if len(folders) > 1:
        combined = root / "_combinations" / _shorten("_".join(folders), 96)
        extension = ".lnk" if os.name == "nt" else ""
        links = [
            (
                (combined / relative).with_name(relative.name + extension),
                primary / relative,
            )
            for _, relative in transfers
            if relative.suffix.lower() != ".json"
        ]
        for shortcut, _ in links:
            shortcut.parent.mkdir(parents=True, exist_ok=True)
        _shortcuts(links)
