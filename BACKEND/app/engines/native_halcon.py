"""Native DSM bridge loading and health. Replace only for an ABI change."""

from __future__ import annotations

import ctypes
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.engines.windows_halcon_runtime import WindowsHalconRuntime


class NativeDsmHalconBridge:
    """Native boundary for the DSM four-camera HDevelop inspection procedure."""

    def __init__(
        self,
        library_path: str,
        *,
        progress: Callable[[str], None] | None = None,
        diagnostic: Callable[[str], None] | None = None,
    ):
        self._dll_directories = []
        self.path = str(Path(library_path).expanduser().resolve())
        architecture = settings.halcon_arch.strip() or (
            "x64-win64" if os.name == "nt" else "x64-linux"
        )
        os.environ["HALCONARCH"] = architecture
        if settings.halcon_root_path is not None:
            halcon_root = str(settings.halcon_root_path)
            os.environ.update(HALCON_ROOT=halcon_root, HALCONROOT=halcon_root)
            if os.name == "nt":
                for folder in (
                    Path(halcon_root) / "bin" / architecture,
                    Path(halcon_root) / "lib" / architecture,
                ):
                    self._add_dll_directory(folder)
        if os.name == "nt":
            self._add_dll_directory(Path(self.path).parent)
        if settings.license_path is not None:
            os.environ["HALCON_LICENSE_FILE"] = str(settings.license_path)
        if settings.algorithm_path is not None:
            os.environ["DSM_ALGO_DIR"] = str(settings.algorithm_path)
        if not Path(self.path).is_file():
            raise RuntimeError(f"HALCON bridge library does not exist: {self.path}")
        if os.name == "nt" and Path(self.path).suffix.lower() != ".dll":
            raise RuntimeError(
                "Windows requires lens_halcon_dsm_bridge.dll; rebuild HALCON-EXPORT "
                "on Windows and update HALCON_BRIDGE_LIB."
            )
        self._windows_runtime = None
        if os.name == "nt" and settings.halcon_root_path is not None:
            self._windows_runtime = WindowsHalconRuntime(
                settings.halcon_root_path,
                architecture,
                progress=progress,
                diagnostic=diagnostic,
            )
            self._windows_runtime.load()
        if progress:
            progress("loading-native-library")
        self.lib = ctypes.CDLL(self.path)
        if progress:
            progress("checking-native-exports")
        try:
            inspect = self.lib.inspect_lens_quad_json
        except AttributeError as exc:
            raise RuntimeError(
                "The configured library uses the obsolete single-image bridge. "
                "Build the DSM four-camera bridge with inspect_lens_quad_json()."
            ) from exc
        inspect.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        inspect.restype = ctypes.c_int
        self._inspect = inspect
        self.lib.bridge_version.argtypes = []
        self.lib.bridge_version.restype = ctypes.c_char_p
        self.lib.bridge_health_json.argtypes = [ctypes.c_char_p, ctypes.c_int]
        self.lib.bridge_health_json.restype = ctypes.c_int
        health_output = ctypes.create_string_buffer(16 * 1024)
        if progress:
            progress("checking-halcon-runtime")
        health_rc = self.lib.bridge_health_json(health_output, len(health_output))
        if health_rc != 0:
            raise RuntimeError(
                f"HALCON health check failed with bridge error {health_rc}"
            )
        health = json.loads(health_output.value.decode("utf-8"))
        if not health.get("ready"):
            raise RuntimeError(str(health.get("error", "HALCON runtime is not ready")))
        self.halcon_version = (
            health.get("halcon_version")
            if isinstance(health.get("halcon_version"), str)
            else None
        )
        if diagnostic and isinstance(health.get("halcon_version"), str):
            diagnostic(
                f"HALCON runtime ready; version={health['halcon_version'][:128]}"
            )
        if progress:
            progress("native-health-ready")

    def _add_dll_directory(self, folder: Path) -> None:
        if folder.is_dir():
            os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"
            if hasattr(os, "add_dll_directory"):
                # Keep directory handles alive for subsequent delayed loads.
                self._dll_directories.append(os.add_dll_directory(str(folder)))

    @property
    def version(self) -> str:
        raw = self.lib.bridge_version()
        return raw.decode() if raw else "dsm-halcon-native"

    def inspect_lens(self, images: dict[str, str]) -> dict[str, Any]:
        missing = [channel for channel in ("h", "d", "n", "p") if channel not in images]
        if missing:
            raise RuntimeError(
                "DSM inspection requires all four camera images; missing channels: "
                + ", ".join(missing)
            )
        output = ctypes.create_string_buffer(1024 * 1024)
        rc = self._inspect(
            images["h"].encode(),
            images["d"].encode(),
            images["n"].encode(),
            images["p"].encode(),
            output,
            len(output),
        )
        if rc != 0:
            raise RuntimeError(f"DSM HALCON bridge error {rc}")
        result = json.loads(output.value.decode("utf-8"))
        if result.get("error"):
            raise RuntimeError(str(result["error"]))
        return result


class UnavailableHalconBridge:
    version = "dsm-halcon-unavailable"

    def __init__(self, reason: str):
        self.reason = reason

    def inspect_lens(self, images: dict[str, str]) -> dict[str, Any]:
        raise RuntimeError(self.reason)
