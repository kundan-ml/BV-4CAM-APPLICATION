"""Launch the small installed worker, not the service's one-file archive."""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from ctypes import wintypes
from multiprocessing.spawn import get_executable
from pathlib import Path

import __main__

_SPAWN_LOCK = threading.Lock()
_STD_INPUT_HANDLE = -10


@contextmanager
def _windows_worker_environment() -> Iterator[None]:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_directory = kernel.GetDllDirectoryW
    get_directory.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    get_directory.restype = wintypes.DWORD
    set_directory = kernel.SetDllDirectoryW
    set_directory.argtypes = [wintypes.LPCWSTR]
    set_directory.restype = wintypes.BOOL
    get_handle = kernel.GetStdHandle
    get_handle.argtypes = [wintypes.DWORD]
    get_handle.restype = wintypes.HANDLE
    set_handle = kernel.SetStdHandle
    set_handle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    set_handle.restype = wintypes.BOOL

    directory = ctypes.create_unicode_buffer(32768)
    if get_directory(len(directory), directory) >= len(directory):
        raise OSError("Unable to capture the current DLL search directory")
    stdin = get_handle(_STD_INPUT_HANDLE)
    if stdin == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())

    # Keep the service bundle DLLs out of the separate worker's search path.
    if not set_directory(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # The backend already has a blocking read on its shutdown pipe.
        # If the child inherits it as stdin, Python startup can block while
        # probing the same pipe. Leave the backend's open file descriptor alone.
        if not set_handle(_STD_INPUT_HANDLE, None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            if not set_handle(_STD_INPUT_HANDLE, stdin):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if not set_directory(directory.value or None):
            raise ctypes.WinError(ctypes.get_last_error())


def worker_executable() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    configured = os.environ.get("LENS_NATIVE_WORKER_DIR")
    directory = (
        Path(configured)
        if configured
        else Path(sys.executable).parent / "halcon-worker"
    )
    if not directory.is_absolute():
        raise RuntimeError(
            "LENS_NATIVE_WORKER_DIR must be an absolute installation path"
        )
    executable = directory / (
        "halcon-worker.exe" if os.name == "nt" else "halcon-worker"
    )
    if not executable.is_file():
        raise RuntimeError(
            f"Packaged HALCON worker is missing: {executable}. "
            "Reinstall the complete new application package, not only lens-service.exe."
        )
    return executable


@contextmanager
def native_worker_launch() -> Iterator[Path | None]:
    executable = worker_executable()
    if executable is None:
        yield None
        return
    # set_executable is process-global: keep its override scoped to start().
    # Leave all source-mode multiprocessing behavior unchanged.
    environment = _windows_worker_environment() if os.name == "nt" else nullcontext()
    with _SPAWN_LOCK, environment:
        previous = get_executable()
        # The target is an importable module, never a function in __main__.
        # Linux spawn otherwise asks the separate worker to execute the
        # service's non-existent extracted portable.py before unpickling it.
        main_metadata = {
            key: getattr(__main__, key)
            for key in ("__file__", "__spec__")
            if hasattr(__main__, key)
        }
        try:
            multiprocessing.set_executable(str(executable))
            __main__.__dict__.pop("__file__", None)
            __main__.__spec__ = None
            yield executable
        finally:
            for key in ("__file__", "__spec__"):
                __main__.__dict__.pop(key, None)
            __main__.__dict__.update(main_metadata)
            multiprocessing.set_executable(previous)
