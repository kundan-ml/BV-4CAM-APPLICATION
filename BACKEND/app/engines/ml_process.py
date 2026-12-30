"""One persistent ML process with bounded JSON IPC; no temporary image copies."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from contextlib import suppress
from pathlib import Path

from app.core.runtime_paths import data_directory, resource_file

PREFIX = "BV4CAM_ML_RESULT "
MAX_REPLY_BYTES = 8 * 1024 * 1024


class MLWorker:
    def __init__(self, executable: str, model_type: str = "detection"):
        self.executable = executable
        directory = data_directory() / "logs"
        directory.mkdir(parents=True, exist_ok=True)
        logfile = (
            "classification-worker.log"
            if model_type == "classification"
            else "ml-worker.log"
        )
        self.log_name = logfile
        self.log = (directory / logfile).open("a", encoding="utf-8")
        environment = os.environ.copy()
        environment["LENS_DATA_DIR"] = str(data_directory())
        environment["PYTHONUNBUFFERED"] = "1"
        if getattr(sys, "frozen", False):
            # Never inject the sidecar's bundled Python/CUDA-independent
            # libraries into the selected external Torch interpreter.
            for key in list(environment):
                if key.startswith(("_PYI_", "_MEIPASS")) or key in {
                    "PYTHONHOME",
                    "PYTHONPATH",
                }:
                    environment.pop(key, None)
            if os.name != "nt":
                original = environment.get("LD_LIBRARY_PATH_ORIG")
                if original:
                    environment["LD_LIBRARY_PATH"] = original
                else:
                    environment.pop("LD_LIBRARY_PATH", None)
        self.replies: queue.Queue = queue.Queue(maxsize=2)
        self._closed = threading.Event()
        self._close_complete = False
        self._request_lock = threading.Lock()
        self._close_lock = threading.Lock()
        try:
            self.process = subprocess.Popen(
                [
                    str(Path(executable).expanduser()),
                    "-u",
                    str(resource_file("ml_worker.py")),
                    model_type,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.log,
                text=True,
                encoding="utf-8",
                env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except BaseException:
            self.log.close()
            raise
        self.reader = threading.Thread(
            target=self._read, name="bv4cam-ml-ipc", daemon=True
        )
        self.reader.start()

    @property
    def is_alive(self) -> bool:
        return (
            not self._closed.is_set()
            and self.process.poll() is None
            and self.reader.is_alive()
        )

    def _offer(self, reply: dict) -> None:
        # A full reply queue must not leave a daemon thread stuck after close.
        while not self._closed.is_set():
            try:
                self.replies.put(reply, timeout=0.1)
                return
            except queue.Full:
                continue

    def _read(self):
        try:
            while not self._closed.is_set():
                line = self.process.stdout.readline(MAX_REPLY_BYTES + 1)
                if not line:
                    break
                if (
                    len(line) > MAX_REPLY_BYTES
                    or len(line.encode("utf-8")) > MAX_REPLY_BYTES
                ):
                    raise ValueError("ML reply exceeded the 8 MiB protocol limit")
                if line.startswith(PREFIX):
                    reply = json.loads(line[len(PREFIX) :])
                    if not isinstance(reply, dict):
                        raise ValueError("Expected a JSON result object")
                    self._offer(reply)
        except (OSError, ValueError) as error:
            self._offer({"error": f"ML worker protocol error: {error}", "fatal": True})
        finally:
            self._offer(
                {
                    "error": f"ML worker exited; see data/logs/{self.log_name}",
                    "fatal": True,
                }
            )

    def inspect(self, images: dict[str, str], timeout: int) -> dict:
        with self._request_lock:
            return self._inspect(images, timeout)

    def inspect_available(self, images: dict[str, str], timeout: int) -> dict:
        with self._request_lock:
            return self._inspect(images, timeout, available_only=True)

    def prepare(self, timeout: int) -> None:
        with self._request_lock:
            self._inspect({}, timeout, prepare=True)

    def _inspect(
        self,
        images: dict[str, str],
        timeout: int,
        *,
        available_only: bool = False,
        prepare: bool = False,
    ) -> dict:
        if not self.is_alive:
            raise RuntimeError(
                f"ML worker stopped; check data/logs/{self.log_name} and restart the backend"
            )
        try:
            payload = {"images": images}
            if prepare:
                payload["prepare"] = True
            if available_only:
                payload["available_only"] = True
            self.process.stdin.write(json.dumps(payload) + "\n")
            self.process.stdin.flush()
            response = self.replies.get(timeout=timeout)
        except (OSError, queue.Empty) as error:
            self.close()
            raise RuntimeError(
                f"ML worker timed out or stopped; see data/logs/{self.log_name}"
            ) from error
        if self._closed.is_set():
            raise RuntimeError("ML worker was closed before inspection completed")
        if response.get("fatal"):
            self.close()
        if response.get("error"):
            raise RuntimeError(response["error"])
        if not isinstance(response.get("result"), dict):
            self.close()
            raise RuntimeError("ML worker returned an invalid result")
        return response["result"]

    def close(self):
        with self._close_lock:
            if self._close_complete:
                return
            self._closed.set()
            try:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=5)
            finally:
                try:
                    self.replies.put_nowait(
                        {"error": "ML worker closed", "fatal": True}
                    )
                except queue.Full:
                    pass
                if self.process.poll() is not None:
                    self.reader.join(timeout=2)
                    if self.reader.is_alive():
                        raise RuntimeError(
                            "ML reader did not stop; refusing to abandon its process pipes"
                        )
                    # BrokenPipe during flush/close is expected after a child
                    # crash. It must not skip closing the other owned handles.
                    for stream in (self.process.stdin, self.process.stdout, self.log):
                        with suppress(OSError, ValueError):
                            stream.close()
                    self._close_complete = True
