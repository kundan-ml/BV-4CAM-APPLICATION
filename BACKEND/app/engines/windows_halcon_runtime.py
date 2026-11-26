"""Pin Windows HALCON dependencies to one selected installation, per worker.

Do not change machine-wide DLL settings or unload libraries owned by Python.
An older installed HALCON may coexist, but must never supply this bridge's DLLs.
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

_LOAD_FLAGS = 0x00000100 | 0x00001000  # DLL_LOAD_DIR | DEFAULT_DIRS
_LIBRARIES = (
    ("halcon.dll", "loading-halcon-core"),
    ("halconcpp.dll", "loading-halcon-cpp"),
    ("hdevenginecpp.dll", "loading-hdevengine-cpp"),
)


def _module_path(name: str) -> Path | None:
    """Ask Windows which file is actually mapped, using pointer-sized handles."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel.GetModuleHandleW.restype = wintypes.HMODULE
    kernel.GetModuleFileNameW.argtypes = [
        wintypes.HMODULE,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    kernel.GetModuleFileNameW.restype = wintypes.DWORD
    handle = kernel.GetModuleHandleW(name)
    if not handle:
        return None
    # Windows extended-length paths are bounded at 32767 WCHARs.
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetModuleFileNameW(handle, buffer, len(buffer))
    if not length or length >= len(buffer):
        raise OSError(f"Unable to verify the loaded Windows HALCON module: {name}")
    return Path(buffer.value)


class WindowsHalconRuntime:
    def __init__(
        self,
        root: Path,
        architecture: str,
        *,
        progress: Callable[[str], None] | None = None,
        diagnostic: Callable[[str], None] | None = None,
    ) -> None:
        self.root = root.resolve()
        self.architecture = architecture
        self.progress = progress
        self.diagnostic = diagnostic
        # Keep these objects alive for delayed native loads for this worker.
        self.libraries: list[ctypes.CDLL] = []

    def _verify(self, actual: Path | None, expected: Path) -> None:
        if actual is None:
            raise RuntimeError(f"HALCON DLL was not loaded: {expected}")
        try:
            matches = actual.samefile(expected)
        except OSError:
            matches = False
        if not matches:
            raise RuntimeError(
                f"HALCON runtime conflict: {expected.name} is loaded from {actual}, "
                f"but the selected installation requires {expected}. "
                "Close the application and select the matching HALCON installation."
            )

    def load(self) -> None:
        if self.architecture != "x64-win64":
            raise RuntimeError(
                "This Windows bridge requires HALCONARCH=x64-win64; "
                f"configured architecture: {self.architecture}"
            )
        folder = self.root / "bin" / self.architecture
        # Preflight every file and already mapped module before any load.
        for name, _ in _LIBRARIES:
            expected = folder / name
            if not expected.is_file():
                raise RuntimeError(f"HALCON runtime DLL is missing: {expected}")
            actual = _module_path(name)
            if actual is not None:
                self._verify(actual, expected)
        for name, stage in _LIBRARIES:
            path = folder / name
            if self.progress:
                self.progress(stage)
            # Absolute path + DLL_LOAD_DIR makes dependencies beside this DLL
            # take precedence over unordered AddDllDirectory user directories.
            library = ctypes.CDLL(str(path), winmode=_LOAD_FLAGS)
            self.libraries.append(library)
            actual = _module_path(name)
            self._verify(actual, path)
            if self.diagnostic:
                self.diagnostic(f"Loaded HALCON module: {name}; path={actual}")
