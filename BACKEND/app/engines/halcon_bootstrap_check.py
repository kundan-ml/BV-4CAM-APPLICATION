"""Exercise the real isolated worker bootstrap without loading a native SDK.

The intentionally absent library must produce the native adapter's precise
missing-file error. Reaching that error proves transport and Python bootstrap,
not HALCON readiness, licensing or successful inspection.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
from pathlib import Path

_ENVIRONMENT_KEYS = (
    "LENS_CONFIG_FILE",
    "LENS_ENV_FILE",
    "LENS_DATA_DIR",
    "STORAGE_ROOT",
    "HALCON_ROOT",
    "HALCONROOT",
    "HALCON_BRIDGE_LIB",
    "HALCON_LICENSE_FILE",
    "HALCON_ARCH",
    "HALCONARCH",
    "DSM_ALGO_DIR",
    "HALCON_STARTUP_TIMEOUT_S",
)


def _simulate_windows_shutdown_reader() -> None:
    if os.name != "nt" or not getattr(sys, "frozen", False) or sys.stdin is None:
        return
    fd = sys.stdin.fileno()
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        return

    started = threading.Event()

    def read_until_parent_closes() -> None:
        started.set()
        # Read the descriptor directly so a blocked probe never holds a Python
        # buffered stream lock during interpreter shutdown.
        os.read(fd, 1)

    threading.Thread(target=read_until_parent_closes, daemon=True).start()
    started.wait()


def run_bootstrap_check() -> int:
    """Fail closed unless the production worker reports our missing library."""
    environment = {key: os.environ.get(key) for key in _ENVIRONMENT_KEYS}
    configuration = None
    original_settings: dict[str, object] = {}
    worker = None
    try:
        _simulate_windows_shutdown_reader()
        with tempfile.TemporaryDirectory(prefix="halcon-bootstrap-check-") as temporary:
            root = Path(temporary).resolve()
            for key in _ENVIRONMENT_KEYS:
                os.environ.pop(key, None)
            os.environ.update(
                LENS_DATA_DIR=str(root),
                STORAGE_ROOT=str(root / "storage"),
                HALCON_STARTUP_TIMEOUT_S="15",
            )
            # Do not import settings before selecting this owned temporary data
            # directory. No workstation config, history or licence is read.
            from app.core.config import settings
            from app.engines.halcon_process import HalconWorkerBridge

            configuration = settings
            overrides = {
                "halcon_root": "",
                "halcon_bridge_lib": "",
                "halcon_license_file": "",
                "halcon_arch": "x64-win64" if os.name == "nt" else "x64-linux",
                "dsm_algo_dir": "",
                "halcon_startup_timeout_s": 15,
            }
            original_settings = {key: getattr(settings, key) for key in overrides}
            for key, value in overrides.items():
                setattr(settings, key, value)

            suffix = ".dll" if os.name == "nt" else ".so"
            library = root / ("intentionally-absent-bootstrap-bridge" + suffix)
            expected = f"HALCON bridge library does not exist: {library}"
            worker = HalconWorkerBridge.__new__(HalconWorkerBridge)
            try:
                # Deliberately use the production default factory. A substitute
                # provider would miss frozen imports of the real native adapter.
                worker.__init__(str(library))
            except RuntimeError as error:
                if str(error) not in {expected, f"RuntimeError: {expected}"}:
                    raise
            else:
                raise RuntimeError("Missing native bridge unexpectedly initialized")
            if worker._startup_stage != "initializing-native-bridge":
                raise RuntimeError(
                    "Missing-library check failed during an unexpected stage: "
                    + worker._startup_stage
                )
            if worker._process is not None or worker._pipe is not None:
                raise RuntimeError("Bootstrap check left a native worker running")
            print(
                json.dumps(
                    {
                        "worker_bootstrap": "ready",
                        "halcon_ready": False,
                        "inspection_executed": False,
                    }
                ),
                flush=True,
            )
            return 0
    except Exception as error:
        stage = getattr(worker, "_startup_stage", "preparing-bootstrap-check")
        print(
            f"HALCON worker bootstrap check failed; stage={stage}; "
            f"{type(error).__name__}: {str(error)[:2048]}",
            file=sys.stderr,
            flush=True,
        )
        return 1
    finally:
        # Initialization failures normally reap the process themselves; retain
        # an explicit final cleanup for unexpected protocol/errors as well.
        try:
            if worker is not None and hasattr(worker, "_lock"):
                worker.close()
        finally:
            if configuration is not None:
                for key, value in original_settings.items():
                    setattr(configuration, key, value)
            for key, value in environment.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
