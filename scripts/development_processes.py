"""Replace only this checkout's development processes, never arbitrary port owners.

No PID files, grep/substring kills, machine-wide node/python kills or additional
dependencies. Live command/cwd and process creation identity establish ownership.
Installed application launchers and personal Chrome windows are not targets.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import NamedTuple


class Process(NamedTuple):
    pid: int
    parent: int
    started: str
    command: tuple[str, ...]
    cwd: Path | None


def _linux_process(pid: int) -> Process | None:
    directory = Path("/proc") / str(pid)
    try:
        if directory.stat().st_uid != os.getuid():
            return None
        fields = (directory / "stat").read_text().rsplit(") ", 1)[1].split()
        if fields[0] == "Z":
            return None
        command = tuple(
            arg.decode(errors="replace")
            for arg in (directory / "cmdline").read_bytes().split(b"\0")
            if arg
        )
        return Process(
            pid,
            int(fields[1]),
            fields[19],
            command,
            (directory / "cwd").resolve(strict=True),
        )
    except (OSError, ValueError, IndexError):
        return None


def _windows_arguments(command: str) -> tuple[str, ...]:
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    count = ctypes.c_int()
    arguments = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not arguments:
        return ()
    try:
        return tuple(arguments[i] for i in range(count.value))
    finally:
        kernel.LocalFree(ctypes.cast(arguments, ctypes.c_void_p))


def _powershell(script: str) -> str:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=True,
    )
    return result.stdout.strip()


def processes() -> dict[int, Process]:
    if os.name != "nt":
        return {
            process.pid: process
            for directory in Path("/proc").iterdir()
            if directory.name.isdigit()
            and (process := _linux_process(int(directory.name))) is not None
        }
    rows = json.loads(
        _powershell(
            "[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
            "@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CreationDate } | "
            "ForEach-Object { @{ pid=[int]$_.ProcessId; parent=[int]$_.ParentProcessId; "
            "started=$_.CreationDate.ToUniversalTime().ToString('yyyyMMddHHmmssffffff'); "
            "command=$_.CommandLine } }) | ConvertTo-Json -Compress"
        )
        or "[]"
    )
    if isinstance(rows, dict):
        rows = [rows]
    return {
        int(row["pid"]): Process(
            int(row["pid"]),
            int(row["parent"]),
            row["started"],
            _windows_arguments(row["command"]),
            None,
        )
        for row in rows
    }


def _path(argument: str, cwd: Path | None) -> Path | None:
    path = Path(argument)
    if not path.is_absolute():
        if cwd is None:
            return None
        path = cwd / path
    return path.resolve()


def is_launcher(process: Process, root: Path) -> bool:
    args = process.command
    # The script must be an actual interpreter argument, not embedded in -c
    # source or another process's text. Setup/check are not running servers.
    index = 1
    while index < len(args) and args[index] in {"-u", "-B"}:
        index += 1
    return (
        len(args) > index
        and _path(args[index], process.cwd) == root / "scripts/develop.py"
        and not any(arg in {"setup", "check"} for arg in args[index + 1 :])
    )


def is_server(process: Process, root: Path) -> bool:
    args = process.command
    if not args:
        return False
    frontend, backend = root / "FRONTEND/NEW", root / "BACKEND"
    if (
        len(args) > 2
        and _path(args[1], process.cwd) == frontend / "node_modules/next/dist/bin/next"
    ):
        return args[2] in {"dev", "start"}
    # Next's child replaces its argv with this title; its exact cwd supplies
    # the checkout identity on Linux. Windows uses the verified parent's tree.
    if process.cwd == frontend and args[0].split(" ", 1)[0] == "next-server":
        return True
    if len(args) >= 4 and args[1:4] == ("-m", "uvicorn", "app.main:app"):
        return (
            process.cwd == backend
            or _path(args[0], process.cwd)
            == root / "build-cache/development/venv/Scripts/python.exe"
        )
    return False


def _browser(process: Process) -> bool:
    return bool(process.command) and Path(process.command[0]).name.lower() in {
        "chrome",
        "chrome.exe",
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "msedge.exe",
    }


def owned_processes(snapshot: dict[int, Process], root: Path) -> dict[int, Process]:
    owned = {
        pid: p
        for pid, p in snapshot.items()
        if pid != os.getpid() and (is_launcher(p, root) or is_server(p, root))
    }
    # Include native/compiler/service children, but never close personal browser
    # processes (or their children) opened by the previous development session.
    while True:
        children = {
            pid: p
            for pid, p in snapshot.items()
            if pid != os.getpid()
            and pid not in owned
            and p.parent in owned
            and not _browser(p)
        }
        if not children:
            return owned
        owned.update(children)


def _signal(process: Process, *, force: bool = False, launcher: bool = False) -> None:
    if os.name == "nt":
        # Keep a Process object/handle and verify its creation time immediately
        # before killing it; never trust a recycled PID from an earlier scan.
        if not process.started.isdigit():
            raise ValueError("Invalid process creation identity")
        _powershell(
            f"$p=Get-Process -Id {process.pid} -ErrorAction SilentlyContinue; "
            f"if ($p -and $p.StartTime.ToUniversalTime().ToString('yyyyMMddHHmmssffffff') -eq '{process.started}') "
            "{ try { $p.Kill() } catch { if (-not $p.HasExited) { throw } } }"
        )
        return
    descriptor = None
    try:
        if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
            descriptor = os.pidfd_open(process.pid)
        current = _linux_process(process.pid)
        if current is None or current.started != process.started:
            return
        selected = (
            signal.SIGKILL if force else signal.SIGINT if launcher else signal.SIGTERM
        )
        if descriptor is not None:
            signal.pidfd_send_signal(descriptor, selected)
        else:
            os.kill(process.pid, selected)
    except ProcessLookupError:
        pass
    finally:
        if descriptor is not None:
            os.close(descriptor)


def stop_previous_development(root: Path, *, timeout: float = 30) -> int:
    root = root.resolve()
    selected = owned_processes(processes(), root)
    if not selected:
        return 0
    print(
        f"Stopping the previous development session ({len(selected)} owned processes)...",
        flush=True,
    )
    for process in selected.values():
        _signal(process, launcher=is_launcher(process, root))
    deadline = time.monotonic() + timeout
    remaining = selected
    while remaining and time.monotonic() < deadline:
        time.sleep(0.15 if os.name != "nt" else 0.5)
        current = processes()
        # A reloader may spawn its last child between discovery and shutdown.
        # Discover that child by the same workspace checks, not by port number.
        for pid, process in owned_processes(current, root).items():
            if pid not in selected or selected[pid].started != process.started:
                _signal(process, launcher=is_launcher(process, root))
                selected[pid] = process
        remaining = {
            pid: p
            for pid, p in selected.items()
            if pid in current and current[pid].started == p.started
        }
    for process in remaining.values():
        _signal(process, force=True)
    if remaining:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = processes()
            if not any(
                pid in current and current[pid].started == p.started
                for pid, p in remaining.items()
            ):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(
                "Previous development processes did not stop; no new services were started"
            )
    return len(selected)
