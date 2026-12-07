"""Stdlib-only spawn target: signal entry before importing configuration/native code.

Do not add settings, HALCON, ML, camera or API imports at module scope. Windows
must import this module while unpickling the child, before entering the target.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import threading
from collections.abc import Callable
from multiprocessing.connection import Connection, wait

from app.engines.halcon_protocol import MAX_MESSAGE, MAX_REQUEST, STARTUP_STAGES


def _watch_parent() -> None:
    parent = multiprocessing.parent_process()
    if parent is not None:
        wait([parent.sentinel])
        # Releasing a stuck native DLL must not depend on Python thread cleanup.
        os._exit(70)


def _worker(
    connection: Connection,
    library: str,
    configuration: dict[str, str],
    factory: Callable | None = None,
) -> None:
    try:

        def progress(stage: str) -> None:
            if stage not in STARTUP_STAGES:
                raise ValueError("Unknown native startup stage")
            connection.send_bytes(json.dumps({"stage": stage}).encode("utf-8"))

        def diagnostic(message: str) -> None:
            connection.send_bytes(
                json.dumps({"diagnostic": message[:4096]}).encode("utf-8")
            )

        # This must precede every application/settings/native import.
        progress("worker-started")
        threading.Thread(
            target=_watch_parent, name="halcon-parent-watch", daemon=True
        ).start()
        progress("importing-runtime-config")
        from app.core.config import settings

        progress("configuring-runtime")
        for key, value in configuration.items():
            setattr(settings, key, value)
        if configuration.get("halcon_root"):
            os.environ["HALCON_ROOT"] = configuration["halcon_root"]
            os.environ["HALCONROOT"] = configuration["halcon_root"]
        if factory is None:
            progress("importing-native-adapter")
            from app.engines.native_halcon import NativeDsmHalconBridge

            progress("initializing-native-bridge")
            bridge = NativeDsmHalconBridge(
                library, progress=progress, diagnostic=diagnostic
            )
        else:
            # Explicit injectable fixtures retain their original one-arg API.
            progress("initializing-native-bridge")
            bridge = factory(library)
        progress("reading-native-version")
        ready = {"ready": True, "version": bridge.version}
        runtime = getattr(bridge, "halcon_version", None)
        if isinstance(runtime, str):
            ready["halcon_version"] = runtime
        connection.send_bytes(json.dumps(ready).encode())
        while True:
            message = json.loads(connection.recv_bytes(MAX_REQUEST))
            try:
                result = bridge.inspect_lens(message["images"])
                response = {"result": result}
            except Exception as error:
                response = {"error": f"{type(error).__name__}: {error}"}
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            if len(encoded) > MAX_MESSAGE:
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
