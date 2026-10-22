"""Private, per-user control channel for replacing a managed application instance."""

from __future__ import annotations

import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.request import ProxyHandler, Request, build_opener


def registry_directory() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "LensInspection" / "instances"


def control_request(record: dict, action: str) -> dict:
    port = int(record["control_port"])
    if not 0 < port < 65536:
        raise ValueError("Invalid control port")
    request = Request(
        f"http://127.0.0.1:{port}/{action}",
        data=b"",
        headers={"Authorization": "Bearer " + record["token"]},
        method="POST",
    )
    with build_opener(ProxyHandler({})).open(request, timeout=2) as response:
        result = json.load(response)
    if result.get("instance") != record["instance"]:
        raise ValueError("Stale launcher identity")
    return result


class LoopbackHTTPServer(ThreadingHTTPServer):
    """Private loopback HTTP never needs a machine-name/reverse-DNS lookup."""

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class LauncherControl:
    def __init__(self, ports: list[int]):
        # Resolve potentially failing profile configuration before opening a socket.
        directory = registry_directory()
        self.stopping = threading.Event()
        self.record = {
            "instance": secrets.token_hex(16),
            "token": secrets.token_hex(32),
            "pid": os.getpid(),
            "ports": ports,
        }
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if not secrets.compare_digest(
                    self.headers.get("Authorization", ""),
                    "Bearer " + owner.record["token"],
                ):
                    self.send_error(403)
                    return
                if self.path not in ("/status", "/stop"):
                    self.send_error(404)
                    return
                if self.path == "/stop":
                    owner.stopping.set()
                body = json.dumps(
                    {"instance": owner.record["instance"], "ports": ports}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass  # Never put the private control credentials in logs.

        self.server = LoopbackHTTPServer(("127.0.0.1", 0), Handler)
        self.record["control_port"] = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.path = directory / (self.record["instance"] + ".json")

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.record), encoding="utf-8")
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.path.unlink(missing_ok=True)
        if self.thread.is_alive():
            self.server.shutdown()
        self.server.server_close()
        if self.thread.ident is not None:
            self.thread.join(timeout=2)


def stop_previous_instances(ports: list[int]) -> bool:
    """Only an authenticated LensInspection launcher may release our ports."""
    stopped = False
    for path in registry_directory().glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not set(ports).intersection(record["ports"]):
                continue
            status = control_request(record, "status")
            if status["ports"] != record["ports"]:
                continue
            control_request(record, "stop")
            stopped = True
        except (OSError, ValueError, KeyError, TypeError):
            # A crashed instance can leave a stale record. Never kill a PID from it.
            continue
    return stopped
