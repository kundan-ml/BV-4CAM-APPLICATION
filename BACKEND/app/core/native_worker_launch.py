"""Launch the small installed worker, not the service's one-file archive."""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from multiprocessing.spawn import get_executable
from pathlib import Path

import __main__

_SPAWN_LOCK = threading.Lock()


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
    with _SPAWN_LOCK:
        previous = get_executable()
        # The target is an importable module, never a function in __main__.
        # Linux spawn otherwise asks the separate worker to execute the
        # service's non-existent extracted portable.py before unpickling it.
        main_metadata = {
            key: getattr(__main__, key)
            for key in ("__file__", "__spec__")
            if hasattr(__main__, key)
        }
        set_directory = None
        directory_buffer = None
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            get_directory = kernel.GetDllDirectoryW
            get_directory.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p]
            get_directory.restype = ctypes.c_uint32
            set_directory = kernel.SetDllDirectoryW
            set_directory.argtypes = [ctypes.c_wchar_p]
            set_directory.restype = ctypes.c_int
            directory_buffer = ctypes.create_unicode_buffer(32768)
            length = get_directory(len(directory_buffer), directory_buffer)
            if length >= len(directory_buffer):
                raise OSError("Unable to capture the current DLL search directory")
            # Do not inherit the large service bundle's DLL search directory.
            if not set_directory(None):
                raise ctypes.WinError(ctypes.get_last_error())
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
            if set_directory is not None:
                if not set_directory(directory_buffer.value or None):
                    raise ctypes.WinError(ctypes.get_last_error())
