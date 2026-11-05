"""Supervised native HALCON process: a hung DLL never owns the API process.

Only image paths and bounded JSON cross this boundary. No algorithm changes,
pixel copying, retry of the failed frame, or invented OK fallback.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import threading
from multiprocessing.connection import Connection, wait
from typing import Callable

from app.core.config import settings
from app.engines.native_halcon import NativeDsmHalconBridge

_MAX_MESSAGE = 8 * 1024 * 1024
_MAX_REQUEST = 32768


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
    threading.Thread(
        target=_watch_parent, name="halcon-parent-watch", daemon=True
    ).start()
    try:
        for key, value in configuration.items():
            setattr(settings, key, value)
        if configuration.get("halcon_root"):
            os.environ["HALCON_ROOT"] = configuration["halcon_root"]
            os.environ["HALCONROOT"] = configuration["halcon_root"]
        bridge = factory(library)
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
        self.reason = None
        self._start()

    @property
    def version(self) -> str:
        return self._version

    def _start(self) -> None:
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
            process.start()
            child.close()
            ready = self._reply(settings.halcon_startup_timeout_s)
            if not ready.get("ready"):
                raise RuntimeError(
                    ready.get("error", "HALCON worker could not initialize")
                )
            self._version = ready["version"]
            self.reason = None
        except BaseException:
            child.close()
            self._stop()
            raise

    def _reply(self, timeout: float) -> dict:
        if not self._pipe.poll(timeout):
            raise TimeoutError("HALCON worker timed out; this frame was not completed")
        response = json.loads(self._pipe.recv_bytes(_MAX_MESSAGE))
        if not isinstance(response, dict):
            raise ValueError("HALCON worker returned an invalid response")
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
