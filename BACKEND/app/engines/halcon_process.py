"""Supervised native HALCON process: a hung DLL never owns the API process.

Only image paths and bounded JSON cross this boundary. No algorithm changes,
pixel copying, retry of the failed frame, or invented OK fallback.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import threading
import time
from logging.handlers import RotatingFileHandler
from multiprocessing.connection import Connection, wait
from typing import Callable

from app.core.config import settings
from app.core.runtime_paths import data_directory
from app.engines.native_halcon import NativeDsmHalconBridge

_MAX_MESSAGE = 8 * 1024 * 1024
_MAX_REQUEST = 32768
_LOG_LOCK = threading.Lock()
_STARTUP_STAGES = {
    "worker-started",
    "configuring-runtime",
    "initializing-native-bridge",
    "loading-halcon-core",
    "loading-halcon-cpp",
    "loading-hdevengine-cpp",
    "loading-native-library",
    "checking-native-exports",
    "checking-halcon-runtime",
    "native-health-ready",
    "reading-native-version",
}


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


def _watch_parent() -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        wait([parent.sentinel])
        # A process-level exit is intentional: this also releases a stuck DLL.
        os._exit(70)


def _worker(
    connection: Connection,
    library: str,
    configuration: dict[str, str],
    factory: Callable = NativeDsmHalconBridge,
) -> None:
    try:

        def progress(stage: str) -> None:
            if stage not in _STARTUP_STAGES:
                raise ValueError("Unknown native startup stage")
            connection.send_bytes(json.dumps({"stage": stage}).encode("utf-8"))

        def diagnostic(message: str) -> None:
            connection.send_bytes(
                json.dumps({"diagnostic": message[:4096]}).encode("utf-8")
            )

        progress("worker-started")
        threading.Thread(
            target=_watch_parent, name="halcon-parent-watch", daemon=True
        ).start()
        progress("configuring-runtime")
        for key, value in configuration.items():
            setattr(settings, key, value)
        if configuration.get("halcon_root"):
            os.environ["HALCON_ROOT"] = configuration["halcon_root"]
            os.environ["HALCONROOT"] = configuration["halcon_root"]
        progress("initializing-native-bridge")
        bridge = (
            factory(library, progress=progress, diagnostic=diagnostic)
            if factory is NativeDsmHalconBridge
            else factory(library)
        )
        progress("reading-native-version")
        connection.send_bytes(
            json.dumps({"ready": True, "version": bridge.version}).encode()
        )
        while True:
            message = json.loads(connection.recv_bytes(_MAX_REQUEST))
            try:
                result = bridge.inspect_lens(message["images"])
                response = {"result": result}
            except Exception as error:
                response = {"error": f"{type(error).__name__}: {error}"}
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            if len(encoded) > _MAX_MESSAGE:
                raise ValueError("HALCON result exceeded IPC limit")
            connection.send_bytes(encoded)
    except (EOFError, BrokenPipeError):
        pass
    except Exception as error:
        try:
            connection.send_bytes(
                json.dumps({"error": f"{type(error).__name__}: {error}"}).encode()
            )
        except (OSError, ValueError):
            pass
    finally:
        connection.close()


class HalconWorkerBridge:
    def __init__(self, library_path: str, *, factory: Callable = NativeDsmHalconBridge):
        self.library_path = library_path
        self._factory = factory
        self._lock = threading.RLock()
        self._process = None
        self._pipe = None
        self._version = "dsm-halcon-isolated"
        self._startup_stage = "starting-native-worker"
        self.reason = None
        self._start()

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
                    raise TimeoutError(
                        f"HALCON startup timed out after {timeout:g}s during {self._startup_stage}; "
                        "see data/logs/halcon-worker.log. No image was inspected."
                    )
                raise TimeoutError(
                    "HALCON worker timed out; this frame was not completed"
                )
            if self._pipe not in ready:
                self._process.join(0)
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
