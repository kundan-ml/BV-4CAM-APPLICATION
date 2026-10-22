"""Count live frontend tabs without relying on unreliable unload HTTP requests."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import suppress
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.launcher_control import control_request

router = APIRouter()


class BrowserTabs:
    def __init__(self, stop, grace: float = 10):
        self.stop = stop
        self.grace = grace
        self.count = 0
        self.pending = None

    def connected(self):
        self.count += 1
        if self.pending:
            self.pending.cancel()
            self.pending = None

    def disconnected(self):
        self.count -= 1
        if self.count == 0:
            self.pending = asyncio.create_task(self.stop_after_grace())

    async def stop_after_grace(self):
        await asyncio.sleep(self.grace)
        if self.count == 0:
            try:
                await asyncio.to_thread(self.stop)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Unable to request launcher shutdown"
                )

    async def close(self):
        if self.pending:
            self.pending.cancel()
            with suppress(asyncio.CancelledError):
                await self.pending


def request_stop():
    control_request(json.loads(os.environ["LENS_LAUNCHER_CONTROL"]), "stop")


tabs = BrowserTabs(request_stop)


@router.websocket("/api/v1/ws/browser-lifecycle")
async def browser_lifecycle(socket: WebSocket):
    if not os.environ.get("LENS_LAUNCHER_CONTROL"):
        await socket.close(code=1008)
        return
    # Only the configured frontend origin can register a browser tab.
    origin = urlsplit(socket.headers.get("origin", ""))
    expected = urlsplit(os.environ.get("LENS_FRONTEND_ORIGIN", ""))
    allowed_hosts = {expected.hostname}
    if expected.hostname in ("localhost", "127.0.0.1", "::1"):
        allowed_hosts.update(("localhost", "127.0.0.1", "::1"))
    try:
        allowed = (
            origin.scheme == expected.scheme
            and origin.port == expected.port
            and origin.hostname in allowed_hosts
        )
    except ValueError:
        allowed = False
    if not allowed:
        await socket.close(code=1008)
        return
    await socket.accept()
    tabs.connected()
    try:
        await socket.send_json({"connected": True})
        while True:
            await socket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        tabs.disconnected()
