"""Supervised native HALCON process: a hung DLL never owns the API process.

Only image paths and bounded JSON cross this boundary. No algorithm changes,
pixel copying, retry of the failed frame, or invented OK fallback.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from multiprocessing.connection import wait
from typing import Callable

from app.core.config import settings
from app.core.native_worker_launch import native_worker_launch
from app.core.runtime_paths import data_directory
from app.engines.halcon_protocol import MAX_MESSAGE as _MAX_MESSAGE
from app.engines.halcon_protocol import MAX_REQUEST as _MAX_REQUEST
from app.engines.halcon_protocol import STARTUP_STAGES as _STARTUP_STAGES
from app.engines.halcon_worker import _worker as _worker

_LOG_LOCK = threading.Lock()


def _diagnostic(message: str, level: int = logging.INFO) -> None:
    """Bounded parent-side logs survive a frozen child stuck inside a native DLL.

    Log stages/errors, never read licence contents or serialize image pixels.
    Open briefly so failed startup does not retain file handles across retries.
    """
    try:
        with _LOG_LOCK:
            folder = data_directory() / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                folder / "halcon-worker.log",
                maxBytes=2_000_000,
                backupCount=2,
                encoding="utf-8",
            )
            try:
                handler.setFormatter(
                    logging.Formatter("%(asctime)s %(levelname)s %(message)s")
                )
                handler.handle(
                    logging.LogRecord(
                        "lens.halcon-worker",
                        level,
                        __file__,
                        0,
                        message[:4096],
                        (),
                        None,
                    )
                )
            finally:
                handler.close()
    except OSError:
        logging.getLogger(__name__).warning("Unable to write HALCON worker diagnostics")


class HalconWorkerBridge:
    def __init__(self, library_path: str, *, factory: Callable | None = None):
        self.library_path = library_path
        self._factory = factory
        self._lock = threading.RLock()
        self._process = None
        self._pipe = None
        self._version = "dsm-halcon-isolated"
        self.halcon_version = None
        self._startup_stage = "starting-native-worker"
        self.reason = None
        self._start()

    @property
    def runtime_loaded(self) -> bool:
        process = self._process
        return process is not None and process.is_alive() and not self.reason

    @property
    def version(self) -> str:
        return self._version

    def _start(self) -> None:
        self._startup_stage = "starting-native-worker"
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=True)
        configuration = {
            "halcon_root": str(settings.halcon_root_path or ""),
            "halcon_license_file": str(settings.license_path or ""),
            "halcon_arch": settings.halcon_arch,
            "dsm_algo_dir": str(settings.algorithm_path or ""),
        }
        process = context.Process(
            target=_worker,
            args=(child, self.library_path, configuration, self._factory),
            name="bv4cam-halcon-native",
            daemon=True,
        )
        self._process, self._pipe = process, parent
        try:
            _diagnostic(
                f"Starting HALCON worker; library={self.library_path}; "
                f"runtime={configuration['halcon_root']}; arch={configuration['halcon_arch']}; "
                f"licence_path={configuration['halcon_license_file']}; "
                f"startup_timeout_s={settings.halcon_startup_timeout_s}"
            )
            _diagnostic(
                f"Worker bootstrap; executable={sys.executable}; "
                f"frozen={bool(getattr(sys, 'frozen', False))}; "
                f"bundle={getattr(sys, '_MEIPASS', '')}; "
                f"archive={os.environ.get('_PYI_ARCHIVE_FILE', '')}; "
                f"process_level={os.environ.get('_PYI_PARENT_PROCESS_LEVEL', '')}"
            )
            with native_worker_launch() as executable:
                _diagnostic(f"Native worker executable={executable or sys.executable}")
                process.start()
            child.close()
            _diagnostic(f"HALCON worker spawned; pid={process.pid}")
            ready = self._reply(settings.halcon_startup_timeout_s, startup=True)
            if not ready.get("ready"):
                raise RuntimeError(
                    ready.get("error", "HALCON worker could not initialize")
                )
            if not isinstance(ready.get("version"), str) or not ready["version"]:
                raise ValueError("HALCON worker returned an invalid startup version")
            self._version = ready["version"]
            self.halcon_version = (
                ready.get("halcon_version")
                if isinstance(ready.get("halcon_version"), str)
                else None
            )
            self.reason = None
            _diagnostic(
                f"HALCON worker ready; pid={process.pid}; bridge={self._version}"
            )
        except BaseException as error:
            _diagnostic(
                f"HALCON startup failed; stage={self._startup_stage}; "
                f"pid={process.pid}; exitcode={process.exitcode}; "
                f"{type(error).__name__}: {error}",
                logging.ERROR,
            )
            child.close()
            self._stop()
            raise

    def _reply(self, timeout: float, *, startup: bool = False) -> dict:
        # Progress must not restart the deadline or let a hung native check run
        # forever. Observe exit as well as IPC so a crashed worker fails promptly.
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            ready = (
                wait([self._pipe, self._process.sentinel], max(0, remaining))
                if remaining > 0
                else []
            )
            if not ready:
                if startup:
                    hint = (
                        " Check logs/process-bootstrap.log for frozen Python entry."
                        if self._startup_stage == "starting-native-worker"
                        else ""
                    )
                    raise TimeoutError(
                        f"HALCON startup timed out after {timeout:g}s during {self._startup_stage}; "
                        f"see data/logs/halcon-worker.log.{hint} No image was inspected."
                    )
                raise TimeoutError(
                    "HALCON worker timed out; this frame was not completed"
                )
            if self._pipe not in ready:
                self._process.join(min(1.0, max(0, deadline - time.monotonic())))
                raise ConnectionError(
                    f"HALCON worker exited during {'startup' if startup else 'inspection'} "
                    f"(exitcode={self._process.exitcode}, stage={self._startup_stage})"
                )
            try:
                response = json.loads(self._pipe.recv_bytes(_MAX_MESSAGE))
            except EOFError as error:
                # Windows can close the pipe just before signalling process
                # exit. Reap briefly within the same deadline for a useful
                # exit code, not a flaky "exitcode=None" crash report.
                self._process.join(min(1.0, max(0, deadline - time.monotonic())))
                raise ConnectionError(
                    f"HALCON worker closed its connection during {'startup' if startup else 'inspection'} "
                    f"(exitcode={self._process.exitcode}, stage={self._startup_stage})"
                ) from error
            if not isinstance(response, dict):
                raise ValueError("HALCON worker returned an invalid response")
            if "diagnostic" in response:
                message = response["diagnostic"]
                if not startup or not isinstance(message, str) or len(message) > 4096:
                    raise ValueError("HALCON worker returned an invalid diagnostic")
                _diagnostic(message)
                continue
            if "stage" in response:
                stage = response["stage"]
                if (
                    not startup
                    or not isinstance(stage, str)
                    or stage not in _STARTUP_STAGES
                ):
                    raise ValueError("HALCON worker returned an invalid startup stage")
                self._startup_stage = stage
                _diagnostic(f"HALCON startup stage={stage}; pid={self._process.pid}")
                continue
            return response

    def inspect_lens(self, images: dict[str, str]) -> dict:
        with self._lock:
            try:
                if self._process is None or not self._process.is_alive():
                    self._stop()
                    self._start()
                encoded = json.dumps({"images": images}).encode("utf-8")
                if len(encoded) > _MAX_REQUEST:
                    raise ValueError("HALCON image paths exceeded IPC limit")
                self._pipe.send_bytes(encoded)
                response = self._reply(settings.halcon_request_timeout_s)
                if response.get("error"):
                    raise RuntimeError(response["error"])
                if not isinstance(response.get("result"), dict):
                    raise ValueError("HALCON worker did not return a result")
                return response["result"]
            except BaseException as error:
                self.reason = f"HALCON worker failed ({type(error).__name__}): {error}"
                _diagnostic(self.reason, logging.ERROR)
                self._stop()
                raise

    def _stop(self) -> None:
        process, pipe = self._process, self._pipe
        if process is not None:
            if process.pid is not None and process.is_alive():
                process.terminate()
                process.join(2)
                if process.is_alive():
                    process.kill()
                    process.join(2)
            if process.pid is not None and process.is_alive():
                raise RuntimeError("HALCON worker could not stop; restart the station")
            process.close()
        if pipe is not None:
            pipe.close()
        self._process = self._pipe = None

    def close(self) -> None:
        with self._lock:
            self._stop()
