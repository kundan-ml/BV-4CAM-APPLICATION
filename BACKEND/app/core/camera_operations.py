"""Event-loop-owned camera inspection admission, shared with batch jobs."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import contextmanager

from fastapi import HTTPException

_active = False


class AutomaticCameraRun:
    def __init__(self):
        self.task: asyncio.Task[None] | None = None
        self.head: int | None = None
        self.completed = 0
        self.error: str | None = None
        self.stopping = False

    @property
    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def snapshot(self) -> dict:
        if self.active:
            status = (
                "stopping"
                if self.stopping
                else ("running" if self.head is not None else "starting")
            )
        else:
            status = "failed" if self.error else "idle"
        return {
            "status": status,
            "head": self.head,
            "completed": self.completed,
            "error": self.error,
        }

    def start(self, run: Callable[[], Awaitable[None]]) -> None:
        self.head = None
        self.completed = 0
        self.error = None
        self.stopping = False
        self.task = asyncio.create_task(run(), name="bv4cam-automatic-camera")

    async def shutdown(self) -> None:
        if self.task is not None and self.active:
            self.stopping = True
            await asyncio.shield(self.task)


automatic_camera = AutomaticCameraRun()


def camera_inspection_active() -> bool:
    return _active or automatic_camera.active


@contextmanager
def camera_inspection():
    global _active
    if camera_inspection_active():
        raise HTTPException(409, "A camera inspection is already in progress")
    _active = True
    try:
        yield
    finally:
        _active = False
