"""One persistent ML process with bounded JSON IPC; no temporary image copies."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from app.core.runtime_paths import data_directory, resource_file

PREFIX = "BV4CAM_ML_RESULT "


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

    def _read(self):
        try:
            for line in self.process.stdout:
                if line.startswith(PREFIX):
                    self.replies.put(json.loads(line[len(PREFIX) :]))
        except (OSError, ValueError) as error:
            self.replies.put({"error": f"ML worker protocol error: {error}"})
        finally:
            self.replies.put({"error": f"ML worker exited; see data/logs/{self.log_name}"})

    def inspect(self, images: dict[str, str], timeout: int) -> dict:
        if self.process.poll() is not None:
            raise RuntimeError(
                f"ML worker stopped; check data/logs/{self.log_name} and restart the backend"
            )
        try:
            self.process.stdin.write(json.dumps({"images": images}) + "\n")
            self.process.stdin.flush()
            response = self.replies.get(timeout=timeout)
        except (OSError, queue.Empty) as error:
            self.close()
            raise RuntimeError(
                f"ML worker timed out or stopped; see data/logs/{self.log_name}"
            ) from error
        if response.get("error"):
            raise RuntimeError(response["error"])
        if not isinstance(response.get("result"), dict):
            raise RuntimeError("ML worker returned an invalid result")
        return response["result"]

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        self.process.stdin.close()
        self.process.stdout.close()
        self.log.close()
